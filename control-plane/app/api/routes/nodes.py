"""
API routes for node management.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.enums import NodeStatus
from app.models.node import NodeCreate, NodeUpdate, NodeHeartbeatUpdate, NodeResponse
from app.repositories.node_repo import NodeRepository
from app.repositories.event_repo import EventRepository
from app.services.node_service import NodeService

router = APIRouter(prefix="/nodes", tags=["nodes"])


def get_node_service(db: AsyncSession = Depends(get_db)) -> NodeService:
    """Dependency for node service."""
    node_repo = NodeRepository(db)
    event_repo = EventRepository(db)
    return NodeService(node_repo, event_repo)


@router.post("/", response_model=NodeResponse, status_code=status.HTTP_201_CREATED)
async def register_node(
    node_data: NodeCreate,
    service: NodeService = Depends(get_node_service),
):
    """Register a new node."""
    try:
        return await service.register_node(node_data)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@router.get("/", response_model=List[NodeResponse])
async def list_nodes(
    status_filter: Optional[NodeStatus] = Query(None, alias="status"),
    region: Optional[str] = None,
    limit: int = Query(100, ge=1, le=1000),
    service: NodeService = Depends(get_node_service),
):
    """List nodes with optional filters."""
    return await service.list_nodes(status=status_filter, region=region, limit=limit)


@router.get("/{node_id}", response_model=NodeResponse)
async def get_node(
    node_id: str,
    service: NodeService = Depends(get_node_service),
):
    """Get node by ID."""
    node = await service.get_node(node_id)
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return node


@router.patch("/{node_id}", response_model=NodeResponse)
async def update_node(
    node_id: str,
    update_data: NodeUpdate,
    service: NodeService = Depends(get_node_service),
):
    """Update node information."""
    node = await service.update_node(node_id, update_data)
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return node


@router.post("/{node_id}/heartbeat", response_model=NodeResponse)
async def process_heartbeat(
    node_id: str,
    heartbeat: NodeHeartbeatUpdate,
    service: NodeService = Depends(get_node_service),
):
    """Process node heartbeat."""
    try:
        node = await service.process_heartbeat(node_id, heartbeat)
        if not node:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
        return node
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get("/eligible/routing", response_model=List[NodeResponse])
async def get_eligible_routing_nodes(
    service: NodeService = Depends(get_node_service),
):
    """Get nodes eligible for traffic routing."""
    return await service.get_eligible_routing_nodes()
