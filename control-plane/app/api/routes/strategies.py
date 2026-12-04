"""
API routes for transfer scheduling strategy versions.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.rbac import (
    PERMISSION_TRANSFER_READ,
    PERMISSION_TRANSFER_WRITE,
    require_permissions,
)
from app.models.strategy import (
    TransferStrategyCreate,
    TransferStrategyListResponse,
    TransferStrategyResponse,
)
from app.repositories.strategy_repo import (
    TransferStrategyAuditRepository,
    TransferStrategyRepository,
)
from app.services.strategy_service import StrategyService

router = APIRouter(prefix="/strategies", tags=["strategies"])


def get_strategy_service(db: AsyncSession = Depends(get_db)) -> StrategyService:
    return StrategyService(TransferStrategyRepository(db), TransferStrategyAuditRepository(db))


@router.post("/transfer", response_model=TransferStrategyResponse, status_code=status.HTTP_201_CREATED)
async def create_transfer_strategy(
    payload: TransferStrategyCreate,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: StrategyService = Depends(get_strategy_service),
):
    """Create a transfer scheduling strategy version, optionally activating it."""
    return await service.create_strategy(payload, actor=principal.actor_id)


@router.get("/transfer", response_model=TransferStrategyListResponse)
async def list_transfer_strategies(
    limit: int = Query(50, ge=1, le=200),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: StrategyService = Depends(get_strategy_service),
):
    """List transfer scheduling strategy versions."""
    return await service.list_strategies(limit=limit)


@router.get("/transfer/{strategy_id}", response_model=TransferStrategyResponse)
async def get_transfer_strategy(
    strategy_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: StrategyService = Depends(get_strategy_service),
):
    """Get a transfer scheduling strategy version."""
    strategy = await service.get_strategy(strategy_id)
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Transfer strategy {strategy_id} not found",
        )
    return strategy


@router.post("/transfer/{strategy_id}/activate", response_model=TransferStrategyResponse)
async def activate_transfer_strategy(
    strategy_id: str,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: StrategyService = Depends(get_strategy_service),
):
    """Activate a transfer scheduling strategy version, deactivating the previous one."""
    strategy = await service.activate_strategy(strategy_id, actor=principal.actor_id)
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Transfer strategy {strategy_id} not found",
        )
    return strategy


@router.post("/transfer/rollback", response_model=TransferStrategyResponse)
async def rollback_transfer_strategy(
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: StrategyService = Depends(get_strategy_service),
):
    """Rollback the active transfer strategy to the previous active version."""
    strategy = await service.rollback_active_strategy(actor=principal.actor_id)
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No previous active transfer strategy available",
        )
    return strategy
