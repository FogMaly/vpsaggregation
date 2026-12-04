"""Administrator-facing network-domain configuration routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.network_domain_credentials import NetworkDomainCredentialConfigurationError
from app.core.rbac import (
    PERMISSION_NETWORK_READ,
    PERMISSION_NETWORK_WRITE,
    require_permissions,
)
from app.models.network_domain import (
    CloudflareCredentialStatus,
    CloudflareCredentialWrite,
    DomainPreflightResult,
    NetworkDomainActivationApply,
    NetworkDomainActivationResponse,
    NetworkDomainDNSApply,
    NetworkDomainDNSMutationResponse,
    NetworkDomainDNSPlan,
    NetworkDomainDraft,
    NetworkDomainDraftResponse,
    NetworkDomainDraftWrite,
    NetworkDomainStatus,
)
from app.repositories.network_domain_repo import NetworkDomainRepository
from app.services.cloudflare_dns_provider import CloudflareDNSProviderError
from app.services.network_domain_service import (
    CloudflareCredentialVerificationError,
    NetworkDomainActivationError,
    NetworkDomainDNSReconciliationError,
    NetworkDomainService,
)


router = APIRouter(prefix="/network-domain", tags=["network-domain"])


def get_network_domain_service(db: AsyncSession = Depends(get_db)) -> NetworkDomainService:
    return NetworkDomainService(NetworkDomainRepository(db))


def get_network_domain_preflight_service() -> NetworkDomainService:
    return NetworkDomainService()


def _raise_activation_http_error(exc: NetworkDomainActivationError) -> None:
    if exc.code == "activation_not_found":
        status_code = 404
    elif exc.code in {"database_commit_failed", "activation_intent_commit_failed"}:
        status_code = 503
    elif exc.code.startswith("headscale_") or exc.code.startswith("tls_"):
        status_code = 502
    else:
        status_code = 409
    raise HTTPException(
        status_code=status_code,
        detail={"error_code": exc.code, "message": str(exc)},
    ) from None


def _raise_dns_reconciliation_http_error(exc: NetworkDomainDNSReconciliationError) -> None:
    if exc.code == "mutation_not_found":
        status_code = 404
    elif exc.code == "database_commit_failed":
        status_code = 503
    elif exc.code.startswith("provider_"):
        status_code = 502
    else:
        status_code = 409
    raise HTTPException(
        status_code=status_code,
        detail={"error_code": exc.code, "message": str(exc)},
    ) from None


@router.get("", response_model=NetworkDomainStatus)
async def get_network_domain_status(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainStatus:
    return await service.status()


@router.post("/preflight", response_model=DomainPreflightResult)
async def preflight_network_domain(
    payload: NetworkDomainDraft,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkDomainService = Depends(get_network_domain_preflight_service),
) -> DomainPreflightResult:
    return await service.preflight(payload)


@router.put("/draft", response_model=NetworkDomainDraftResponse)
async def save_network_domain_draft(
    payload: NetworkDomainDraftWrite,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainDraftResponse:
    try:
        current = await service.status()
        if current.revision != payload.expected_revision:
            raise ValueError("network domain draft revision changed")
        draft = NetworkDomainDraft(
            domain=payload.domain,
            dns_provider=payload.dns_provider,
        )
        return await service.save_draft(
            draft,
            actor=principal.actor_id,
            expected_revision=payload.expected_revision,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.put("/cloudflare-credential", response_model=CloudflareCredentialStatus)
async def save_cloudflare_credential(
    payload: CloudflareCredentialWrite,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> CloudflareCredentialStatus:
    try:
        current = await service.status()
        if (
            current.desired_domain != payload.domain
            or current.revision != payload.expected_revision
            or current.dns_provider != "cloudflare"
        ):
            raise ValueError("network domain draft changed before credential update")
        return await service.save_cloudflare_credential(payload, actor=principal.actor_id)
    except HTTPException:
        raise
    except CloudflareCredentialVerificationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except NetworkDomainCredentialConfigurationError:
        raise HTTPException(
            status_code=503,
            detail="DNS credential encryption is unavailable",
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/dns-plan", response_model=NetworkDomainDNSPlan)
async def get_network_domain_dns_plan(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainDNSPlan:
    try:
        return await service.dns_plan()
    except (ValueError, NetworkDomainCredentialConfigurationError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except CloudflareDNSProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("/dns-apply", response_model=NetworkDomainDNSMutationResponse)
async def apply_network_domain_dns(
    payload: NetworkDomainDNSApply,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainDNSMutationResponse:
    try:
        return await service.apply_dns(payload, actor=principal.actor_id)
    except HTTPException:
        raise
    except (ValueError, NetworkDomainCredentialConfigurationError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except CloudflareDNSProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.get("/dns-mutations", response_model=list[NetworkDomainDNSMutationResponse])
async def list_network_domain_dns_mutations(
    limit: int = Query(20, ge=1, le=100),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> list[NetworkDomainDNSMutationResponse]:
    return await service.dns_mutations(limit)


@router.post(
    "/dns-mutations/{mutation_id}/reconcile",
    response_model=NetworkDomainDNSMutationResponse,
)
async def reconcile_network_domain_dns_mutation(
    mutation_id: str = Path(pattern=r"^ndm_[0-9a-f]{32}$"),
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainDNSMutationResponse:
    try:
        _resource_id, contract = await service.dns_reconciliation_approval_contract(mutation_id)
        return await service.reconcile_dns_mutation(
            mutation_id,
            actor=principal.actor_id,
            approved_contract=contract,
        )
    except HTTPException:
        raise
    except NetworkDomainDNSReconciliationError as exc:
        _raise_dns_reconciliation_http_error(exc)


@router.post("/activate", response_model=NetworkDomainActivationResponse)
async def activate_network_domain(
    payload: NetworkDomainActivationApply,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainActivationResponse:
    try:
        _resource_id, contract = await service.activation_approval_contract()
        return await service.activate(
            payload,
            actor=principal.actor_id,
            approved_contract=contract,
        )
    except HTTPException:
        raise
    except NetworkDomainActivationError as exc:
        _raise_activation_http_error(exc)


@router.post(
    "/activations/{activation_id}/reconcile",
    response_model=NetworkDomainActivationResponse,
)
async def reconcile_network_domain_activation(
    activation_id: str = Path(pattern=r"^nda_[0-9a-f]{32}$"),
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkDomainService = Depends(get_network_domain_service),
) -> NetworkDomainActivationResponse:
    try:
        _resource_id, contract = await service.reconciliation_approval_contract(activation_id)
        return await service.reconcile_activation(
            activation_id,
            actor=principal.actor_id,
            approved_contract=contract,
        )
    except HTTPException:
        raise
    except NetworkDomainActivationError as exc:
        _raise_activation_http_error(exc)
