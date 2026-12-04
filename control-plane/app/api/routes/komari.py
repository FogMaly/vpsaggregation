"""
Komari read-only import API routes.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.principal import NodePrincipal, require_node_access
from app.core.rbac import PERMISSION_NETWORK_WRITE, require_permissions
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository
from app.services.komari_asset_audit_service import KomariAssetAuditService
from app.services.komari_import_service import KomariImportService

router = APIRouter(prefix="/komari", tags=["komari-import"])


class KomariImportRequest(BaseModel):
    sqlite_path: Optional[str] = Field(default=None, description="Read-only path to Komari sqlite database")
    json_path: Optional[str] = Field(default=None, description="Path to exported Komari client JSON")
    source_name: str = "komari"
    keep_draft: bool = True
    sync_metrics: bool = True


async def get_service(db: AsyncSession = Depends(get_db)) -> KomariImportService:
    return KomariImportService(NodeRepository(db), EventRepository(db))


async def get_asset_audit_service(db: AsyncSession = Depends(get_db)) -> KomariAssetAuditService:
    return KomariAssetAuditService(
        NodeRepository(db),
        NodeMetricSampleRepository(db),
        EventRepository(db),
    )


@router.post("/import", status_code=status.HTTP_200_OK)
async def import_komari_clients(
    payload: KomariImportRequest,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: KomariImportService = Depends(get_service),
):
    """Import Komari clients from a local SQLite or JSON export without touching Komari."""
    if bool(payload.sqlite_path) == bool(payload.json_path):
        raise HTTPException(status_code=400, detail="Provide exactly one of sqlite_path or json_path")
    try:
        rows = service.read_sqlite(payload.sqlite_path) if payload.sqlite_path else service.read_json(payload.json_path)
        return await service.import_rows(
            rows,
            source_name=payload.source_name,
            keep_draft=payload.keep_draft,
            sync_metrics=payload.sync_metrics,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/nodes/{node_id}/asset-audit", status_code=status.HTTP_200_OK)
async def ingest_asset_audit(
    node_id: str,
    payload: dict,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: KomariAssetAuditService = Depends(get_asset_audit_service),
):
    """Record a redacted asset audit report submitted through a Komari-managed node channel."""
    require_node_access(principal, node_id)
    try:
        return await service.ingest(node_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
