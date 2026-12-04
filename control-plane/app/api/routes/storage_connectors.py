"""Administrator-only storage connector registry and connectivity tests."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AdminPrincipal
from app.core.config import settings
from app.core.db import get_db
from app.core.rbac import (
    PERMISSION_STORAGE_READ,
    PERMISSION_STORAGE_WRITE,
    require_permissions,
)
from app.core.storage_credentials import StorageCredentialKeyUnavailableError
from app.models.storage_connector import (
    StorageConnectorCreate,
    StorageConnectorKind,
    StorageConnectorResponse,
    StorageConnectorStatus,
    StorageConnectorTestResponse,
    StorageConnectorUpdate,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.storage_connector_repo import StorageConnectorRepository
from app.services.storage_connector_probe import StorageConnectorProbe
from app.services.storage_connector_service import (
    StorageConnectorConflictError,
    StorageConnectorNodeNotFoundError,
    StorageConnectorNotFoundError,
    StorageConnectorService,
)


router = APIRouter(
    prefix="/storage/connectors",
    tags=["storage-connectors"],
)


def get_storage_connector_service(
    db: AsyncSession = Depends(get_db),
) -> StorageConnectorService:
    return StorageConnectorService(
        StorageConnectorRepository(db),
        NodeRepository(db),
        probe=StorageConnectorProbe(
            timeout_seconds=settings.storage.connector_timeout_seconds,
        ),
    )


def _credential_key_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Storage credential encryption is not configured",
    )


def _test_error_status(error_code: str) -> int:
    if error_code == "connector_disabled":
        return status.HTTP_409_CONFLICT
    if error_code == "timeout":
        return status.HTTP_504_GATEWAY_TIMEOUT
    if error_code in {
        "configuration_error",
        "credential_key_unavailable",
        "credentials_unreadable",
    }:
        return status.HTTP_503_SERVICE_UNAVAILABLE
    return status.HTTP_502_BAD_GATEWAY


@router.post("/", response_model=StorageConnectorResponse, status_code=status.HTTP_201_CREATED)
async def create_storage_connector(
    payload: StorageConnectorCreate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_WRITE)),
    service: StorageConnectorService = Depends(get_storage_connector_service),
):
    """Register connector metadata and encrypt any write-only credentials."""
    try:
        return await service.create_connector(payload)
    except StorageCredentialKeyUnavailableError:
        raise _credential_key_error() from None
    except StorageConnectorConflictError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Storage connector conflicts with an existing connector",
        ) from None
    except StorageConnectorNodeNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storage connector node was not found",
        ) from None
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Storage connector conflicts with an existing connector",
        ) from None


@router.get("/", response_model=list[StorageConnectorResponse])
async def list_storage_connectors(
    kind: Optional[StorageConnectorKind] = None,
    enabled: Optional[bool] = None,
    connector_status: Optional[StorageConnectorStatus] = Query(None, alias="status"),
    node_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: StorageConnectorService = Depends(get_storage_connector_service),
):
    """List connector configuration and health without credential material."""
    return await service.list_connectors(
        kind=kind,
        enabled=enabled,
        connector_status=connector_status,
        node_id=node_id,
        limit=limit,
        offset=offset,
    )


@router.get("/{connector_id}", response_model=StorageConnectorResponse)
async def get_storage_connector(
    connector_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: StorageConnectorService = Depends(get_storage_connector_service),
):
    """Get one redacted connector record."""
    connector = await service.get_connector(connector_id)
    if connector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storage connector not found",
        )
    return connector


@router.patch("/{connector_id}", response_model=StorageConnectorResponse)
async def update_storage_connector(
    connector_id: str,
    payload: StorageConnectorUpdate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_WRITE)),
    service: StorageConnectorService = Depends(get_storage_connector_service),
):
    """Update connector metadata or replace/clear its write-only credentials."""
    try:
        connector = await service.update_connector(connector_id, payload)
    except StorageCredentialKeyUnavailableError:
        raise _credential_key_error() from None
    except StorageConnectorConflictError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Storage connector conflicts with an existing connector",
        ) from None
    except StorageConnectorNodeNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storage connector node was not found",
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid storage connector configuration",
        ) from None
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Storage connector conflicts with an existing connector",
        ) from None
    if connector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storage connector not found",
        )
    return connector


@router.delete("/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_storage_connector(
    connector_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_WRITE)),
    service: StorageConnectorService = Depends(get_storage_connector_service),
):
    """Delete connector configuration; the control plane stores no file body."""
    if not await service.delete_connector(connector_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storage connector not found",
        )


@router.post(
    "/{connector_id}/test",
    response_model=StorageConnectorTestResponse,
    responses={
        409: {"model": StorageConnectorTestResponse},
        502: {"model": StorageConnectorTestResponse},
        503: {"model": StorageConnectorTestResponse},
        504: {"model": StorageConnectorTestResponse},
    },
)
async def test_storage_connector(
    connector_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_WRITE)),
    service: StorageConnectorService = Depends(get_storage_connector_service),
):
    """Probe connector metadata only; file content is never proxied."""
    try:
        result = await service.test_connector(connector_id)
    except StorageConnectorNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storage connector not found",
        ) from None
    if result.error_code:
        return JSONResponse(
            status_code=_test_error_status(result.error_code),
            content=jsonable_encoder(result),
        )
    return result
