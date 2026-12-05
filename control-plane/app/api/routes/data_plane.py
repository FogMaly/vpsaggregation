"""Node-owned data-plane status endpoint."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db
from app.core.enums import NodeStatus
from app.core.principal import (
    NodePrincipal,
    get_direct_node_principal,
    get_serial_managed_node_principal,
)
from app.models.data_plane import NodeDataPlaneStatusReport, NodeDataPlaneStatusResponse
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.node_repo import NodeRepository
from app.services.data_plane_status_service import DataPlaneStatusError, DataPlaneStatusService
from app.services.provider_cert_service import ProviderCertificateError, sign_provider_csr
from app.services.relay_v2_service import relay_v2_store


router = APIRouter(prefix="/nodes/self", tags=["data-plane"])


class ProviderEmptyCatalogVerifyRequest(BaseModel):
    sequence: int = Field(..., ge=1)
    release_sha256: str = Field(..., min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    process_id: int = Field(..., ge=1, le=2_147_483_647)
    process_started_at_unix: int = Field(..., ge=1)


class ProviderCertificateSignRequest(BaseModel):
    csr_pem: str = Field(..., min_length=64, max_length=16384)


class ProviderCertificateSignResponse(BaseModel):
    node_id: str
    certificate_pem: str
    ca_certificate_pem: str
    san_ips: list[str]
    san_dns: list[str]
    serial_hex: str
    not_before: str
    not_after: str


def get_data_plane_status_service(
    db: AsyncSession = Depends(get_db),
) -> DataPlaneStatusService:
    return DataPlaneStatusService(DataPlaneStatusRepository(db))


def require_direct_node_credential(
    principal: NodePrincipal = Depends(get_direct_node_principal),
) -> NodePrincipal:
    # get_node_principal also supports administrators and legacy scoped keys
    # for older routes.  A process heartbeat is stronger: only the current
    # versioned per-node credential may assert it.
    if (
        principal.is_admin
        or not principal.node_id
        or principal.auth_method != "node_token"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct node credential required",
        )
    return principal


def require_serial_managed_node_credential(
    principal: NodePrincipal = Depends(get_serial_managed_node_principal),
) -> NodePrincipal:
    """Require a node credential whose transaction already owns the serial gate."""
    return require_direct_node_credential(principal)


@router.put("/data-plane-status", response_model=NodeDataPlaneStatusResponse)
async def report_data_plane_status(
    payload: NodeDataPlaneStatusReport,
    response: Response,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: DataPlaneStatusService = Depends(get_data_plane_status_service),
) -> NodeDataPlaneStatusResponse:
    """Accept one authenticated process report using server receipt time."""
    response.headers["Cache-Control"] = "no-store"
    try:
        result = await service.receive(str(principal.node_id), payload)
    except DataPlaneStatusError as exc:
        code_status = (
            status.HTTP_422_UNPROCESSABLE_ENTITY
            if exc.code in {
                "observed_time_out_of_bounds",
                "process_time_invalid",
                "timestamp_out_of_range",
            }
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(status_code=code_status, detail={"code": exc.code}) from None
    node_id = str(principal.node_id)
    if payload.reported_up and payload.provider_status == "healthy" and payload.provider_endpoint:
        relay_v2_store.update_provider_endpoint(node_id, payload.provider_endpoint)
    elif not payload.reported_up or payload.provider_status != "healthy":
        relay_v2_store.clear_provider_endpoint(node_id)
    return result


@router.post("/provider-verify", response_model=NodeDataPlaneStatusResponse)
async def verify_empty_provider_catalog(
    payload: ProviderEmptyCatalogVerifyRequest,
    response: Response,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: DataPlaneStatusService = Depends(get_data_plane_status_service),
) -> NodeDataPlaneStatusResponse:
    """Verify a healthy, storage-authorized Provider generation even when its catalog is empty."""
    response.headers["Cache-Control"] = "no-store"
    try:
        verified = await service.verify_provider_inventory(
            str(principal.node_id),
            generation=(
                payload.release_sha256,
                int(payload.process_id),
                int(payload.process_started_at_unix),
            ),
            declared_sequence=int(payload.sequence),
        )
    except DataPlaneStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code},
        ) from None
    if verified is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "provider_status_missing"},
        )
    return service.to_response(verified)


@router.post("/provider-certificate", response_model=ProviderCertificateSignResponse)
async def issue_self_provider_certificate(
    payload: ProviderCertificateSignRequest,
    response: Response,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    db: AsyncSession = Depends(get_db),
) -> ProviderCertificateSignResponse:
    """Sign a local Provider CSR with the FogNAS Private CA for an already pool-authorized node.

    Fail-closed boundary:
    - Requires a live, non-revoked per-node credential.
    - Requires the node to ALREADY be authorized by an Admin in an enabled `storage` resource pool.
    - SAN is bound strictly to `nodes.ip_address` in the control-plane DB (never CSR SANs).
    """
    response.headers["Cache-Control"] = "no-store"
    node_id = str(principal.node_id)
    node = await NodeRepository(db).get_by_node_id(node_id)
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "node_not_found"})
    raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
    if raw_status in {NodeStatus.DRAFT.value, NodeStatus.DISABLED.value} or node.access_token_revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "node_not_active"})

    dp_repo = DataPlaneStatusRepository(db)
    authorized_ids = await dp_repo.authorized_provider_ids((node_id,))
    if node_id not in authorized_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "provider_storage_authority_missing",
                "message": "Node must be added to an enabled storage resource pool by an administrator before certificate issuance",
            },
        )

    try:
        issued = sign_provider_csr(
            payload.csr_pem,
            node_id=node_id,
            registered_ip=str(node.ip_address or ""),
            ca_cert_path=settings.transfer.provider_ca_file,
            ca_key_path=settings.transfer.provider_ca_key_file,
            validity_days=settings.transfer.provider_cert_validity_days,
            allow_non_global_ip=(settings.environment in {"local", "test"}),
        )
    except ProviderCertificateError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from None

    return ProviderCertificateSignResponse(
        node_id=issued.node_id,
        certificate_pem=issued.certificate_pem,
        ca_certificate_pem=issued.ca_certificate_pem,
        san_ips=list(issued.san_ips),
        san_dns=list(issued.san_dns),
        serial_hex=issued.serial_hex,
        not_before=issued.not_before.isoformat(),
        not_after=issued.not_after.isoformat(),
    )
