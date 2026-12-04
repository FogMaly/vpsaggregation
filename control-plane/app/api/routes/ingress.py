"""
API routes for ingress management.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.rbac import (
    PERMISSION_NETWORK_READ,
    PERMISSION_NETWORK_WRITE,
    require_permissions,
)
from app.models.ingress import IngressCreate, IngressResponse
from app.repositories.event_repo import EventRepository
from app.repositories.ingress_repo import IngressRepository
from app.repositories.node_repo import NodeRepository
from app.services.ingress_service import IngressService

router = APIRouter(prefix="/ingress", tags=["ingress"])


def get_ingress_service(db: AsyncSession = Depends(get_db)) -> IngressService:
    """Dependency for ingress service."""
    return IngressService(IngressRepository(db), NodeRepository(db), EventRepository(db))


@router.post("/", response_model=IngressResponse, status_code=status.HTTP_201_CREATED)
async def create_ingress(
    ingress_data: IngressCreate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: IngressService = Depends(get_ingress_service),
):
    """Create a new ingress configuration."""
    try:
        return await service.create_ingress(ingress_data)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@router.post("/{ingress_id}/publish", response_model=IngressResponse)
async def publish_ingress(
    ingress_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: IngressService = Depends(get_ingress_service),
):
    """Publish an ingress configuration."""
    result = await service.publish_ingress(ingress_id)
    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingress {ingress_id} not found")
    return result


@router.get("/active/{path}", response_model=Optional[IngressResponse])
async def get_active_ingress(
    path: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: IngressService = Depends(get_ingress_service),
):
    """Get active ingress for a path."""
    return await service.get_active_ingress(path)


@router.get("/published", response_model=List[IngressResponse])
async def list_published_ingresses(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: IngressService = Depends(get_ingress_service),
):
    """List all published ingresses."""
    return await service.list_published()


@router.post("/rotate/{path}", response_model=IngressResponse)
async def rotate_ingress(
    path: str,
    new_target_node_id: str = Query(..., alias="target_node_id"),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: IngressService = Depends(get_ingress_service),
):
    """Rotate ingress to a new target node."""
    try:
        result = await service.rotate_ingress(path, new_target_node_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingress for path {path} not found")
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.post("/cleanup", response_model=dict)
async def cleanup_expired_ingresses(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: IngressService = Depends(get_ingress_service),
):
    """Clean up expired ingresses."""
    count = await service.cleanup_expired()
    return {"cleaned": count}
