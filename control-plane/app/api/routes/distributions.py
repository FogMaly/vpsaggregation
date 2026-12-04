"""Admin-submitted dynamic distribution and node-bound publication receipts."""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.routes.data_plane import require_direct_node_credential
from app.api.routes.transfers import get_transfer_service
from app.core.auth import AdminPrincipal
from app.core.principal import NodePrincipal
from app.core.transfer_events import transfer_event_bus
from app.core.rbac import (
    PERMISSION_STORAGE_WRITE,
    PERMISSION_STORAGE_READ,
    PERMISSION_TRANSFER_READ,
    PERMISSION_TRANSFER_WRITE,
    require_permissions,
)
from app.models.distribution import (
    DistributionCreate,
    DistributionPreview,
    DistributionResponse,
    DistributionTaskORM,
)
from app.models.transfer import DownloadPlanORM
from app.services.distribution_service import DistributionService, DistributionPreflightError
from app.services.file_access_service import TransferAuthorizationError
from app.services.transfer_service import TransferService

router = APIRouter(prefix="/distributions", tags=["distributions"])


def service(transfers: TransferService = Depends(get_transfer_service)):
    return DistributionService(transfers.request_repo.session, transfers)


def translate(exc):
    if isinstance(exc, DistributionPreflightError):
        return HTTPException(409, jsonable_encoder({"code": "distribution_not_ready", "assessment": exc.assessment}))
    if isinstance(exc, TransferAuthorizationError):
        return HTTPException(403, "distribution content access denied")
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    if isinstance(exc, (ValueError, IntegrityError)):
        return HTTPException(409, "distribution state or idempotency conflict")
    return HTTPException(503, "distribution inspection or planning unavailable")


@router.get("", response_model=list[DistributionResponse])
async def list_distributions(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    svc: DistributionService = Depends(service),
):
    return list((await svc.session.execute(
        select(DistributionTaskORM).order_by(
            DistributionTaskORM.created_at.desc(), DistributionTaskORM.task_id.desc()
        ).limit(limit).offset(offset)
    )).scalars())


@router.get("/readiness")
async def distribution_readiness(
    node_id: str | None = Query(None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@-]*$"),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    svc: DistributionService = Depends(service),
):
    try:
        return await svc.readiness(node_id)
    except (LookupError, RuntimeError) as exc:
        raise translate(exc) from None


@router.post("/preview")
async def preview_distribution(
    payload: DistributionPreview,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ, PERMISSION_STORAGE_READ)),
    svc: DistributionService = Depends(service),
):
    try:
        return await svc.preview(payload)
    except (LookupError, ValueError, RuntimeError) as exc:
        raise translate(exc) from None


@router.post("", response_model=DistributionResponse, status_code=201)
async def create_distribution(
    payload: DistributionCreate,
    principal: AdminPrincipal = Depends(
        require_permissions(PERMISSION_TRANSFER_WRITE, PERMISSION_STORAGE_WRITE)
    ),
    svc: DistributionService = Depends(service),
):
    try:
        task = await svc.create(payload, actor_id=principal.actor_id)
        transfer_event_bus.notify("distribution_created", task.task_id)
        return task
    except (
        TransferAuthorizationError,
        LookupError,
        ValueError,
        RuntimeError,
        IntegrityError,
    ) as exc:
        raise translate(exc) from None


@router.get("/publications")
async def list_publications(
    principal: NodePrincipal = Depends(require_direct_node_credential),
    svc: DistributionService = Depends(service),
):
    return await svc.publications(principal.node_id)


@router.post("/{task_id}/published", response_model=DistributionResponse)
async def acknowledge_publication(
    task_id: str,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    svc: DistributionService = Depends(service),
):
    try:
        task = await svc.published(task_id, principal.node_id)
        transfer_event_bus.notify("distribution_published", task.task_id)
        return task
    except (
        TransferAuthorizationError,
        LookupError,
        ValueError,
        RuntimeError,
        IntegrityError,
    ) as exc:
        raise translate(exc) from None


@router.get("/{task_id}", response_model=DistributionResponse)
async def get_distribution(
    task_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    svc: DistributionService = Depends(service),
):
    row = (
        await svc.session.execute(
            select(DistributionTaskORM).where(DistributionTaskORM.task_id == task_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "distribution not found")
    return row


@router.get("/{task_id}/progress")
async def distribution_progress(
    task_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    svc: DistributionService = Depends(service),
):
    task = (await svc.session.execute(select(DistributionTaskORM).where(
        DistributionTaskORM.task_id == task_id
    ))).scalar_one_or_none()
    if task is None:
        raise HTTPException(404, "distribution not found")
    # Explicit projection: download plans also contain signed credentials.
    hops = []
    for stage, request_id, sender, receiver in (
        ("seeding", task.seed_request_id, task.source_node_id, task.primary_node_id),
        ("delivering", task.delivery_request_id, task.primary_node_id, task.consumer_id),
    ):
        plan = (await svc.session.execute(select(DownloadPlanORM).where(
            DownloadPlanORM.request_id == request_id
        ).order_by(DownloadPlanORM.created_at.desc(), DownloadPlanORM.id.desc()).limit(1))).scalar_one_or_none()
        hops.append({
            "stage": stage, "sender_id": sender, "receiver_id": receiver,
            "status": plan.status if plan else "pending",
            "progress_bytes": plan.progress_bytes if plan else 0,
            "total_bytes": task.size_bytes,
            "completed_at": plan.completed_at if plan else None,
        })
    return {"task": DistributionResponse.model_validate(task), "hops": hops}
