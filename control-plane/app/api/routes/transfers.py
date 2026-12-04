"""
API routes for transfer requests, download plans, and reports.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Annotated, List

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Query, Request, Response, Security, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.config import settings
from app.core.auth import (
    ADMIN_BROWSER_COOKIE_NAME,
    AdminPrincipal,
    admin_authorization_value,
    api_key_header,
    node_id_for_api_key,
    resolve_admin_principal,
)
from app.core.db import get_db
from app.core.transfer_events import (
    MAX_STREAM_LIFETIME_SECONDS,
    StreamLimitExceededError,
    transfer_event_bus,
)
from app.core.principal import (
    NodePrincipal,
    get_direct_node_principal,
    node_token_header,
    require_node_access,
    require_same_node,
)
from app.core.rbac import (
    PERMISSION_TRANSFER_READ,
    PERMISSION_TRANSFER_WRITE,
    enforce_permissions,
    require_permissions,
)
from app.models.transfer import (
    DownloadPlanResponse,
    TransferChunkProgressBatchCreate,
    TransferChunkProgressBatchResponse,
    TransferChunkProgressCreate,
    TransferChunkResponse,
    TransferCandidatePreviewCreate,
    TransferCandidateResponse,
    TransferOverviewResponse,
    TransferPlanActionCreate,
    TransferPlanClaimCreate,
    TransferPlanPreviewResponse,
    TransferReportCreate,
    TransferReportResponse,
    TransferRequestBySearchCreate,
    TransferStrategyImpactResponse,
    TransferRequestCreate,
    TransferRequestResponse,
)
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.strategy_repo import TransferStrategyRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.strategy_service import StrategyService
from app.services.file_access_service import TransferAuthorizationError
from app.services.transfer_service import PlanRetryBudgetExhausted, TransferService

router = APIRouter(prefix="/transfers", tags=["transfers"])

TransferRoutePrincipal = AdminPrincipal | NodePrincipal


def require_admin_or_direct_node(permission: str):
    """Authorize one transfer route as an exact admin or direct node actor.

    Browser/API administrators retain the existing transfer RBAC matrix.  A
    node must present its versioned ``X-Node-Token`` directly; legacy scoped
    API keys cannot select the node branch.  Mixed node/admin credentials are
    rejected so credential precedence can never change the audited actor.
    """
    if permission not in {PERMISSION_TRANSFER_READ, PERMISSION_TRANSFER_WRITE}:
        raise ValueError("Mixed transfer dependency contains an unknown permission")

    async def dependency(
        node_token: str | None = Security(node_token_header),
        api_key: str | None = Security(api_key_header),
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
        browser_session: Annotated[
            str | None,
            Cookie(alias=ADMIN_BROWSER_COOKIE_NAME),
        ] = None,
        db: AsyncSession = Depends(get_db),
    ) -> TransferRoutePrincipal:
        if node_token:
            if api_key or authorization or browser_session:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Ambiguous transfer credentials",
                )
            principal = await get_direct_node_principal(
                node_token=node_token,
                db=db,
            )
            return require_direct_node_credential(principal)

        # A legacy node-scoped X-API-Key is authenticated, but it is neither a
        # direct node token nor an administrator credential.  Deny it as an
        # authorization failure instead of silently treating it as admin.
        if api_key and node_id_for_api_key(api_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Direct node credential required",
            )
        principal = await resolve_admin_principal(
            api_key=api_key,
            authorization=admin_authorization_value(
                authorization,
                browser_session,
            ),
            session=db,
        )
        enforce_permissions(principal, permission)
        return principal

    dependency.required_permissions = frozenset({permission})  # type: ignore[attr-defined]
    dependency.allows_direct_node = True  # type: ignore[attr-defined]
    return dependency


def get_transfer_service(db: AsyncSession = Depends(get_db)) -> TransferService:
    return TransferService(
        TransferRequestRepository(db),
        DownloadPlanRepository(db),
        TransferReportRepository(db),
        FileManifestRepository(db),
        ProviderInventoryRepository(db),
        NodeRepository(db),
        ProviderReputationRepository(db),
        StrategyService(TransferStrategyRepository(db)),
    )


def _raise_transfer_http_error(
    exc: Exception,
    *,
    value_status: int = status.HTTP_400_BAD_REQUEST,
    runtime_status: int = status.HTTP_503_SERVICE_UNAVAILABLE,
) -> None:
    if isinstance(exc, (TransferAuthorizationError, PermissionError)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=value_status, detail=str(exc)) from None
    if isinstance(exc, RuntimeError):
        raise HTTPException(status_code=runtime_status, detail=str(exc)) from None
    raise exc


@router.get("/stream")
async def stream_transfer_events(
    request: Request,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
):
    """Authenticated Server-Sent Events stream for transfer state transitions.

    Uses the existing HttpOnly session cookie / Bearer / X-API-Key auth, never
    query-string credentials, and emits sanitized state-change notifications only.
    """
    max_lifetime = MAX_STREAM_LIFETIME_SECONDS
    if principal.expires_at is not None:
        exp = principal.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        remaining = (exp - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
        max_lifetime = min(max_lifetime, max(5.0, remaining))

    # Enforce per-actor / global stream quota before starting streaming response
    try:
        probe_queue = transfer_event_bus.acquire(principal.actor_id)
    except StreamLimitExceededError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from None

    generator = transfer_event_bus.stream(
        principal.actor_id,
        is_disconnected=request.is_disconnected,
        max_lifetime_seconds=max_lifetime,
        queue=probe_queue,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/provider-ca")
async def get_provider_ca_bundle(
    response: Response,
    _: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
):
    """Serve the configured public Provider TLS CA certificate bundle for consumers."""
    response.headers["Cache-Control"] = "no-store"
    raw_path = str(getattr(settings.transfer, "provider_ca_file", "") or "").strip()
    if not raw_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Provider CA bundle is not configured on this control plane",
        )
    ca_path = Path(raw_path)
    if not ca_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Configured Provider CA bundle file was not found",
        )
    try:
        pem_text = ca_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read Provider CA bundle: {exc}",
        ) from None
    if "PRIVATE KEY" in pem_text.upper() or "-----BEGIN CERTIFICATE-----" not in pem_text:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Configured Provider CA file is not a valid public certificate bundle",
        )
    digest = hashlib.sha256(pem_text.encode("utf-8")).hexdigest()
    return {
        "ca_pem": pem_text,
        "sha256": f"sha256:{digest}",
    }


@router.get("/overview", response_model=TransferOverviewResponse)
async def get_transfer_overview(
    limit: int = Query(20, ge=1, le=200),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """Return network-level transfer metrics and recent activity."""
    return await service.get_overview(limit=limit)


@router.post("/requests", response_model=TransferRequestResponse, status_code=status.HTTP_201_CREATED)
async def create_request(
    payload: TransferRequestCreate,
    auto_plan: bool = Query(True, description="Try to generate an active download plan immediately"),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    service: TransferService = Depends(get_transfer_service),
):
    """Create a consumer transfer request."""
    if isinstance(principal, NodePrincipal):
        require_node_access(principal, payload.consumer_id)
    try:
        created = await service.create_request(payload, auto_plan=auto_plan)
        transfer_event_bus.notify("request_created", created.request_id)
        return created
    except Exception as exc:
        _raise_transfer_http_error(exc, value_status=status.HTTP_409_CONFLICT)


@router.post("/requests/by-search", response_model=TransferRequestResponse, status_code=status.HTTP_201_CREATED)
async def create_request_by_search(
    payload: TransferRequestBySearchCreate,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    service: TransferService = Depends(get_transfer_service),
):
    """Search a file manifest and create a transfer request for the selected result."""
    if isinstance(principal, NodePrincipal):
        require_node_access(principal, payload.consumer_id)
    try:
        created = await service.create_request_by_search(payload)
        transfer_event_bus.notify("request_created", created.request_id)
        return created
    except Exception as exc:
        _raise_transfer_http_error(exc, value_status=status.HTTP_409_CONFLICT)


@router.get("/requests/{request_id}", response_model=TransferRequestResponse)
async def get_request(
    request_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """Get one transfer request."""
    request = await service.get_request(request_id)
    if not request:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Transfer request {request_id} not found")
    return request


@router.get("/requests", response_model=List[TransferRequestResponse])
async def list_requests(
    consumer_id: str,
    limit: int = Query(100, ge=1, le=500),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """List transfer requests for a consumer."""
    return await service.list_requests_for_consumer(consumer_id, limit=limit)


@router.get("/requests/{request_id}/candidates", response_model=TransferCandidateResponse)
async def list_candidate_providers(
    request_id: str,
    limit: int = Query(20, ge=1, le=100),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """List scored candidate providers for one transfer request."""
    try:
        return await service.list_candidate_providers(request_id, limit=limit)
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.post("/requests/{request_id}/candidates/preview", response_model=TransferCandidateResponse)
async def preview_candidate_providers(
    request_id: str,
    payload: TransferCandidatePreviewCreate,
    limit: int = Query(20, ge=1, le=100),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """Preview scored candidate providers with draft strategy weights without activating them."""
    try:
        return await service.preview_candidate_providers(request_id, payload.weights, limit=limit)
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.post("/requests/strategy-impact", response_model=TransferStrategyImpactResponse)
async def preview_strategy_impact(
    payload: TransferCandidatePreviewCreate,
    consumer_id: str | None = None,
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(20, ge=1, le=100),
    candidate_limit: int = Query(10, ge=1, le=50),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """Preview draft strategy impact across recent transfer requests."""
    try:
        return await service.preview_recent_request_impact(
            payload.weights,
            consumer_id=consumer_id,
            status_filter=status_filter,
            limit=limit,
            candidate_limit=candidate_limit,
        )
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.post("/requests/{request_id}/plan", response_model=DownloadPlanResponse, status_code=status.HTTP_201_CREATED)
async def create_download_plan(
    request_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: TransferService = Depends(get_transfer_service),
):
    """Generate a size-aware, resumable download plan for a request."""
    try:
        plan = await service.create_download_plan(request_id)
        transfer_event_bus.notify("plan_created", plan.plan_id)
        return plan
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.get("/requests/{request_id}/plan-preview", response_model=TransferPlanPreviewResponse)
async def preview_download_plan(
    request_id: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    service: TransferService = Depends(get_transfer_service),
):
    """Preview size-aware scheduling without creating a plan."""
    request = await service.get_request(request_id)
    if not request:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Transfer request {request_id} not found")
    if isinstance(principal, NodePrincipal):
        require_node_access(principal, request.consumer_id)
    try:
        return await service.preview_download_plan(request_id)
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.post("/requests/reconcile", response_model=dict)
async def reconcile_pending_requests(
    content_hash: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: TransferService = Depends(get_transfer_service),
):
    """Try to generate plans for pending transfer requests."""
    result = await service.plan_pending_requests(content_hash=content_hash, limit=limit)
    if isinstance(result, dict) and result.get("planned_count"):
        transfer_event_bus.notify("requests_reconciled")
    return result


@router.get("/requests/{request_id}/plans", response_model=List[DownloadPlanResponse])
async def list_request_plans(
    request_id: str,
    limit: int = Query(20, ge=1, le=100),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """List generated download plans for one request."""
    try:
        return await service.list_plans_for_request(request_id, limit=limit)
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.get("/plans", response_model=List[DownloadPlanResponse])
async def list_consumer_plans(
    consumer_id: str,
    status_filter: str = Query("claimable", alias="status"),
    worker_id: str | None = Query(None, min_length=1, max_length=128),
    limit: int = Query(100, ge=1, le=500),
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: TransferService = Depends(get_transfer_service),
):
    """List non-expired download plans for a consumer node."""
    require_node_access(principal, consumer_id)
    status_value = status_filter if status_filter else None
    try:
        return await service.list_plans_for_consumer(
            consumer_id,
            status=status_value,
            limit=limit,
            worker_id=worker_id,
        )
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.post("/plans/{plan_id}/retry", response_model=DownloadPlanResponse, status_code=status.HTTP_201_CREATED)
async def retry_failed_plan(
    plan_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: TransferService = Depends(get_transfer_service),
):
    """Manually retry a failed download plan while excluding its failed providers."""
    try:
        retried = await service.retry_failed_plan(plan_id)
        transfer_event_bus.notify("plan_retried", retried.plan_id)
        return retried
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.get("/plans/{plan_id}", response_model=DownloadPlanResponse)
async def get_plan(
    plan_id: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    service: TransferService = Depends(get_transfer_service),
):
    """Get one download plan."""
    try:
        plan = (
            await service.get_plan_for_admin(plan_id)
            if isinstance(principal, AdminPrincipal)
            else await service.get_plan(plan_id)
        )
    except Exception as exc:
        _raise_transfer_http_error(exc)
    if not plan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Download plan {plan_id} not found")
    if isinstance(principal, NodePrincipal):
        require_node_access(principal, plan.consumer_id)
    return plan


@router.get("/plans/{plan_id}/chunks", response_model=List[TransferChunkResponse])
async def list_plan_chunks(
    plan_id: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    service: TransferService = Depends(get_transfer_service),
):
    """List persisted chunks in deterministic byte order."""
    try:
        if isinstance(principal, AdminPrincipal):
            return await service.list_chunks_for_admin(plan_id)
        plan = await service.get_plan(plan_id)
        if not plan:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Download plan {plan_id} not found")
        require_node_access(principal, plan.consumer_id)
        return await service.list_chunks_for_plan(plan_id)
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.post("/plans/{plan_id}/claim", response_model=DownloadPlanResponse)
async def claim_plan(
    plan_id: str,
    payload: TransferPlanClaimCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: TransferService = Depends(get_transfer_service),
):
    """Atomically lease a plan to one consumer worker."""
    try:
        plan = await service.get_plan(plan_id)
    except Exception as exc:
        _raise_transfer_http_error(exc)
    if not plan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Download plan {plan_id} not found")
    require_node_access(principal, plan.consumer_id)
    try:
        claimed = await service.claim_plan(
            plan_id,
            worker_id=payload.worker_id,
            lease_seconds=payload.lease_seconds,
        )
        transfer_event_bus.notify("plan_claimed", plan_id)
        return claimed
    except PlanRetryBudgetExhausted as exc:
        # The service closed the plan and returned its request to the planner.
        # Persist that before the error response; the request-scoped session
        # rolls back on any raised HTTP error.
        await service.plan_repo.session.commit()
        transfer_event_bus.notify("plan_failed", plan_id)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except Exception as exc:
        _raise_transfer_http_error(
            exc,
            value_status=status.HTTP_409_CONFLICT,
            runtime_status=status.HTTP_409_CONFLICT,
        )


@router.put("/plans/{plan_id}/chunks/progress-batch", response_model=TransferChunkProgressBatchResponse)
async def update_chunk_progress_batch(
    plan_id: str,
    payload: TransferChunkProgressBatchCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: TransferService = Depends(get_transfer_service),
):
    """Record a batch of monotonic chunk progress updates in one DB transaction."""
    expected_consumer = None if principal.is_admin else principal.node_id
    try:
        result = await service.update_chunk_progress_batch(
            plan_id,
            payload,
            expected_consumer_id=expected_consumer,
        )
    except Exception as exc:
        _raise_transfer_http_error(
            exc,
            value_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            runtime_status=status.HTTP_409_CONFLICT,
        )
    if result.updated > 0:
        transfer_event_bus.notify_coalesced("chunk_progress", plan_id)
    return result


@router.put("/plans/{plan_id}/chunks/{chunk_id}/progress", response_model=TransferChunkResponse)
async def update_chunk_progress(
    plan_id: str,
    chunk_id: str,
    payload: TransferChunkProgressCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: TransferService = Depends(get_transfer_service),
):
    """Record monotonic chunk progress and renew the worker lease."""
    expected_consumer = None if principal.is_admin else principal.node_id
    try:
        updated = await service.update_chunk_progress(
            plan_id,
            chunk_id,
            payload,
            expected_consumer_id=expected_consumer,
        )
    except Exception as exc:
        _raise_transfer_http_error(
            exc,
            value_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            runtime_status=status.HTTP_409_CONFLICT,
        )
    if payload.attempt_scope != "endpoint":
        # Endpoint failures are path evidence and change no chunk state.
        transfer_event_bus.notify_coalesced("chunk_progress", plan_id)
    return updated


@router.post("/plans/{plan_id}/actions", response_model=DownloadPlanResponse)
async def apply_plan_action(
    plan_id: str,
    payload: TransferPlanActionCreate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    service: TransferService = Depends(get_transfer_service),
):
    """Pause, resume, or cancel a transfer plan."""
    try:
        plan = await service.get_plan_for_admin(plan_id)
    except Exception as exc:
        _raise_transfer_http_error(exc)
    if not plan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Download plan {plan_id} not found")
    try:
        updated = await service.apply_plan_action(plan_id, payload.action)
        transfer_event_bus.notify(f"plan_{payload.action}", plan_id)
        return updated
    except Exception as exc:
        _raise_transfer_http_error(exc, value_status=status.HTTP_409_CONFLICT)


@router.post("/plans/{plan_id}/reports", response_model=TransferReportResponse, status_code=status.HTTP_201_CREATED)
async def create_report(
    plan_id: str,
    payload: TransferReportCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: TransferService = Depends(get_transfer_service),
):
    """Submit a transfer result report."""
    require_node_access(principal, payload.participant_id)
    try:
        plan = await service.get_plan(plan_id)
    except Exception as exc:
        _raise_transfer_http_error(exc)
    if not plan:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Download plan {plan_id} not found")
    require_same_node(plan.consumer_id, payload.participant_id)
    try:
        report = await service.create_report(plan_id, payload)
        transfer_event_bus.notify("plan_reported", plan_id)
        if (
            payload.success
            and plan.requested_offset == 0
            and payload.bytes_transferred == plan.requested_length == plan.total_bytes
        ):
            from app.api.routes.desktop import cleanup_multi_node_replicas
            from app.services.desktop_upload_service import desktop_upload_store

            cleaned, replica_providers = await asyncio.to_thread(
                desktop_upload_store.mark_delivered_with_replicas,
                plan.content_hash,
                plan.consumer_id,
            )
            if cleaned:
                now_utc = datetime.utcnow()
                relay_id = str(
                    getattr(settings.transfer, "desktop_upload_relay_node_id", "fs-cp-upload-relay")
                    or "fs-cp-upload-relay"
                ).strip()
                inv = await service.inventory_repo.get_for_provider_content(relay_id, plan.content_hash)
                dirty = False
                if inv is not None:
                    inv.status = "unavailable"
                    inv.unavailable_reason = "delivered_cleanup"
                    inv.unavailable_at = now_utc
                    dirty = True
                for rep in replica_providers:
                    rep_id = str(rep.get("provider_id") or "").strip()
                    if not rep_id:
                        continue
                    rep_inv = await service.inventory_repo.get_for_provider_content(rep_id, plan.content_hash)
                    if rep_inv is not None:
                        rep_inv.status = "unavailable"
                        rep_inv.unavailable_reason = "delivered_cleanup"
                        rep_inv.unavailable_at = now_utc
                        dirty = True
                if dirty:
                    await service.inventory_repo.session.commit()
                if replica_providers:
                    await cleanup_multi_node_replicas(
                        service.inventory_repo.session,
                        content_hash=plan.content_hash,
                        replica_providers=replica_providers,
                    )
        return report
    except Exception as exc:
        _raise_transfer_http_error(exc)


@router.get("/plans/{plan_id}/reports", response_model=List[TransferReportResponse])
async def list_reports(
    plan_id: str,
    limit: int = Query(100, ge=1, le=500),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    service: TransferService = Depends(get_transfer_service),
):
    """List transfer reports for one download plan."""
    try:
        return await service.list_reports_for_plan(plan_id, limit=limit)
    except Exception as exc:
        _raise_transfer_http_error(exc)
