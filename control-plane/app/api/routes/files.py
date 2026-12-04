"""
API routes for file manifests and provider inventory.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.api.routes.transfers import get_transfer_service
from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.principal import NodePrincipal, require_node_access
from app.core.rbac import (
    PERMISSION_STORAGE_READ,
    PERMISSION_STORAGE_WRITE,
    require_permissions,
)
from app.models.file import (
    FileAccessPolicyResponse,
    FileAvailabilityResponse,
    FileManifestCreate,
    FileManifestResponse,
    FileNodeAccessMutation,
    ProviderInventoryCreate,
    ProviderInventoryResponse,
    ProviderInventoryUpdate,
    ProviderProfileResponse,
    StorageBackendResponse,
    StorageOverviewResponse,
)
from app.repositories.file_repo import (
    FileManifestRepository,
    ProviderInventoryRepository,
    ProviderReputationRepository,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.strategy_repo import TransferStrategyRepository
from app.services.data_plane_status_service import DataPlaneStatusError
from app.services.file_access_service import TransferAuthorizationError
from app.services.file_service import FileService
from app.services.strategy_service import StrategyService
from app.services.transfer_service import TransferService

router = APIRouter(prefix="/files", tags=["files"])
providers_router = APIRouter(prefix="/providers", tags=["providers"])


def get_file_service(db: AsyncSession = Depends(get_db)) -> FileService:
    return FileService(
        FileManifestRepository(db),
        ProviderInventoryRepository(db),
        NodeRepository(db),
        ProviderReputationRepository(db),
        StrategyService(TransferStrategyRepository(db)),
    )


@router.post("/manifests", response_model=FileManifestResponse, status_code=status.HTTP_201_CREATED)
async def upsert_manifest(
    payload: FileManifestCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: FileService = Depends(get_file_service),
):
    """Create or update a file manifest by content hash."""
    require_node_access(principal, payload.created_by)
    try:
        return await service.upsert_manifest(payload, actor_node_id=str(principal.node_id))
    except PermissionError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manifest owner authorization required",
        ) from None


@router.get("/manifests", response_model=List[FileManifestResponse])
async def list_manifests(
    q: Optional[str] = Query(None, min_length=1),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    if q:
        return await service.search_manifests(query=q, limit=limit, offset=offset)
    return await service.list_manifests(limit=limit, offset=offset)


@router.get("/search", response_model=List[FileManifestResponse])
async def search_manifests(
    q: str = Query(..., min_length=1),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    return await service.search_manifests(query=q, limit=limit, offset=offset)


@router.get("/storage/backend", response_model=StorageBackendResponse)
async def get_storage_backend(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    return service.storage_backend()


@router.get("/storage/overview", response_model=StorageOverviewResponse)
async def get_storage_overview(
    limit: int = Query(50, ge=1, le=200),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
    transfer_service: TransferService = Depends(get_transfer_service),
):
    report_summary = await transfer_service.report_repo.summary()
    return await service.storage_overview(
        limit=limit, bytes_transferred=report_summary["bytes_transferred"]
    )


@router.get("/search/availability", response_model=List[FileAvailabilityResponse])
async def search_with_availability(
    q: str = Query(..., min_length=1),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    providers_per_file: int = Query(5, ge=1, le=20),
    constraints_json: Optional[str] = Query(None),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    return await service.search_with_availability(
        query=q,
        limit=limit,
        offset=offset,
        providers_per_file=providers_per_file,
        constraints_json=constraints_json,
    )


@router.get("/{content_hash}/manifest", response_model=FileManifestResponse)
async def get_manifest(
    content_hash: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    manifest = await service.get_manifest(content_hash)
    if not manifest:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File manifest {content_hash} not found",
        )
    return manifest


@router.post("/{content_hash}/access/grants", response_model=FileAccessPolicyResponse)
async def grant_file_node_access(
    content_hash: str,
    payload: FileNodeAccessMutation,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_WRITE)),
    service: FileService = Depends(get_file_service),
):
    manifest = await service.get_manifest(content_hash)
    if manifest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File manifest {content_hash} not found",
        )
    try:
        return await service.grant_node_access(
            manifest.content_hash,
            payload.consumer_id,
            expected_trust_domain=manifest.trust_domain,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except TransferAuthorizationError:
        raise HTTPException(
            status_code=409,
            detail="Target node is not active in the file trust domain",
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post(
    "/{content_hash}/access/grants/{consumer_id}/revoke",
    response_model=FileAccessPolicyResponse,
)
async def revoke_file_node_access(
    content_hash: str,
    consumer_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_WRITE)),
    service: FileService = Depends(get_file_service),
):
    try:
        mutation = FileNodeAccessMutation(consumer_id=consumer_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid consumer node identifier") from None
    manifest = await service.get_manifest(content_hash)
    if manifest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File manifest {content_hash} not found",
        )
    try:
        return await service.revoke_node_access(
            manifest.content_hash,
            mutation.consumer_id,
            expected_trust_domain=manifest.trust_domain,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/{content_hash}/providers", response_model=List[ProviderInventoryResponse])
async def list_content_providers(
    content_hash: str,
    limit: int = Query(100, ge=1, le=500),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    return await service.list_content_providers(content_hash, limit=limit)


@providers_router.get("/profiles", response_model=List[ProviderProfileResponse])
async def list_provider_profiles(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    return await service.list_provider_profiles(limit=limit, offset=offset)


@providers_router.get("/{provider_id}/profile", response_model=ProviderProfileResponse)
async def get_provider_profile(
    provider_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    profile = await service.get_provider_profile(provider_id)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider profile {provider_id} not found",
        )
    return profile


@providers_router.post(
    "/{provider_id}/inventory",
    response_model=ProviderInventoryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def declare_inventory(
    provider_id: str,
    payload: ProviderInventoryCreate,
    plan_pending: bool = Query(True),
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: FileService = Depends(get_file_service),
    transfer_service: TransferService = Depends(get_transfer_service),
):
    require_node_access(principal, provider_id)
    try:
        inventory = await service.declare_inventory(
            provider_id,
            payload,
            actor_node_id=str(principal.node_id),
        )
        if plan_pending:
            await transfer_service.plan_pending_requests(content_hash=inventory.content_hash)
        return inventory
    except LookupError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except DataPlaneStatusError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Provider data plane is not currently eligible",
        ) from None
    except (PermissionError, TransferAuthorizationError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Provider data access denied",
        ) from None


@providers_router.get("/{provider_id}/inventory", response_model=List[ProviderInventoryResponse])
async def list_provider_inventory(
    provider_id: str,
    limit: int = Query(100, ge=1, le=500),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_STORAGE_READ)),
    service: FileService = Depends(get_file_service),
):
    return await service.list_provider_inventory(provider_id, limit=limit)


@providers_router.patch("/{provider_id}/inventory/{inventory_id}", response_model=ProviderInventoryResponse)
async def update_inventory(
    provider_id: str,
    inventory_id: str,
    payload: ProviderInventoryUpdate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: FileService = Depends(get_file_service),
):
    require_node_access(principal, provider_id)
    try:
        updated = await service.update_inventory(
            provider_id,
            inventory_id,
            payload,
            actor_node_id=str(principal.node_id),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except (PermissionError, TransferAuthorizationError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Provider data access denied",
        ) from None
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Inventory {inventory_id} not found",
        )
    return updated


@providers_router.delete("/{provider_id}/inventory/{content_hash}", status_code=status.HTTP_204_NO_CONTENT)
async def disable_provider_content(
    provider_id: str,
    content_hash: str,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: FileService = Depends(get_file_service),
):
    require_node_access(principal, provider_id)
    try:
        disabled = await service.disable_provider_content(
            provider_id,
            content_hash,
            actor_node_id=str(principal.node_id),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except (PermissionError, TransferAuthorizationError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Provider data access denied",
        ) from None
    if not disabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Inventory for provider {provider_id} and content {content_hash} not found",
        )
