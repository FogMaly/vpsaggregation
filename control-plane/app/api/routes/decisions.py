"""
API routes for routing decisions.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.enums import Direction, TrafficClass
from app.core.rbac import (
    PERMISSION_NETWORK_READ,
    PERMISSION_NETWORK_WRITE,
    require_permissions,
)
from app.models.decision import DecisionResponse
from app.repositories.decision_repo import DecisionRepository
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeRepository
from app.services.decision_service import DecisionService

router = APIRouter(prefix="/decisions", tags=["decisions"])


def get_decision_service(db: AsyncSession = Depends(get_db)) -> DecisionService:
    """Dependency for decision service."""
    return DecisionService(DecisionRepository(db), NodeRepository(db), EventRepository(db))


@router.post("/", response_model=DecisionResponse, status_code=status.HTTP_201_CREATED)
async def make_decision(
    direction: Direction,
    ingress_path: Optional[str] = None,
    traffic_class: TrafficClass = TrafficClass.DEFAULT,
    target_region: Optional[str] = None,
    target_tags: Optional[List[str]] = Query(None),
    service_name: Optional[str] = None,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: DecisionService = Depends(get_decision_service),
):
    """Make a routing decision."""
    try:
        return await service.make_decision(
            direction=direction,
            ingress_path=ingress_path,
            traffic_class=traffic_class,
            target_region=target_region,
            target_tags=target_tags,
            service_name=service_name,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))


@router.get("/active/{ingress_path}", response_model=Optional[DecisionResponse])
async def get_active_decision(
    ingress_path: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: DecisionService = Depends(get_decision_service),
):
    """Get active decision for an ingress path."""
    return await service.get_active_decision(ingress_path)


@router.post("/failover/{failed_node_id}", response_model=Optional[DecisionResponse])
async def failover(
    failed_node_id: str,
    ingress_path: Optional[str] = None,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: DecisionService = Depends(get_decision_service),
):
    """Handle failover when a node fails."""
    return await service.failover(failed_node_id, ingress_path)


@router.get("/", response_model=List[DecisionResponse])
async def list_decisions(
    decision_type: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    db: AsyncSession = Depends(get_db),
):
    """List recent decisions."""
    repo = DecisionRepository(db)
    if decision_type:
        from app.core.enums import DecisionType
        try:
            dt = DecisionType(decision_type)
            decisions = await repo.list_by_type(dt, limit=limit)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid decision type: {decision_type}")
    else:
        decisions = await repo.list(order_by="created_at", desc=True, limit=limit)
    return [DecisionResponse.model_validate(d) for d in decisions]
