"""Server-enforced scoped API for external operational Agents."""
from __future__ import annotations

from dataclasses import asdict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.transfers import get_transfer_service
from app.core.agent_auth import (
    AgentPrincipal,
    authenticate_agent_api_key,
    enforce_agent_rate_limit,
    enforce_agent_intent_rate_limit,
    require_agent_scopes,
)
from app.core.db import get_db
from app.core.enums import DecisionType, NodeStatus
from app.models.agent_api import (
    AgentDecisionResponse,
    AgentHealthResponse,
    AgentIngressResponse,
    AgentNodeResponse,
    AgentNetworkIdentityResponse,
    AgentNetworkLinkResponse,
    AgentNetworkPolicyResponse,
    AgentNetworkRouteResponse,
    AgentNetworkServiceResponse,
    AgentOverlayHealthResponse,
    AgentOverlayNodeListResponse,
    AgentOverlayNodeResponse,
    AgentReadinessCheck,
    AgentReadinessResponse,
    AgentResourcePoolResponse,
    AgentRelayRegionResponse,
    AgentTransferFailure,
    AgentTransferMetrics,
    AgentTransferOverviewResponse,
    AgentTransferPlan,
    AgentTransferProvider,
    AgentTransferReport,
    AgentTransferRequest,
)
from app.models.agent_operation import AgentIntentCreate, AgentIntentKind, AgentOperationResponse
from app.models.resource_pool import ResourcePoolType
from app.repositories.decision_repo import DecisionRepository
from app.repositories.agent_operation_repo import AgentOperationRepository
from app.repositories.ingress_repo import IngressRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.resource_pool_repo import ResourcePoolRepository
from app.services.health_service import HealthService
from app.services.agent_operation_service import (
    AgentOperationBudgetExceeded,
    AgentOperationConflict,
    AgentOperationNotFound,
    AgentOperationService,
)
from app.services.overlay_service import (
    OverlayAuthenticationError,
    OverlayConfigurationError,
    OverlayDisabledError,
    OverlayResponseError,
    OverlayService,
    OverlayServiceError,
    OverlayTimeoutError,
    OverlayUnavailableError,
    OverlayUpstreamError,
)
from app.services.transfer_service import TransferService


router = APIRouter(
    prefix="/api/agent/v1",
    tags=["agent-scoped"],
    dependencies=[Depends(enforce_agent_rate_limit)],
)


def get_agent_health_service(request: Request) -> HealthService:
    service = getattr(request.app.state, "health_service", None)
    if service is not None:
        return service
    manager = getattr(request.app.state, "worker_manager", None)
    return HealthService(
        worker_status_provider=manager.status if manager is not None else None,
    )


def get_agent_node_repository(db: AsyncSession = Depends(get_db)) -> NodeRepository:
    return NodeRepository(db)


def get_agent_resource_pool_repository(
    db: AsyncSession = Depends(get_db),
) -> ResourcePoolRepository:
    return ResourcePoolRepository(db)


def get_agent_ingress_repository(db: AsyncSession = Depends(get_db)) -> IngressRepository:
    return IngressRepository(db)


def get_agent_decision_repository(db: AsyncSession = Depends(get_db)) -> DecisionRepository:
    return DecisionRepository(db)


def get_agent_network_repository(db: AsyncSession = Depends(get_db)) -> NetworkRepository:
    return NetworkRepository(db)


def get_agent_operation_service(db: AsyncSession = Depends(get_db)) -> AgentOperationService:
    return AgentOperationService(AgentOperationRepository(db))


def get_agent_overlay_service() -> OverlayService:
    return OverlayService()


def get_agent_transfer_service(db: AsyncSession = Depends(get_db)) -> TransferService:
    return get_transfer_service(db)


def _overlay_http_error(exc: OverlayServiceError) -> HTTPException:
    if isinstance(exc, OverlayDisabledError):
        return HTTPException(status_code=503, detail="Overlay provider is disabled")
    if isinstance(exc, OverlayConfigurationError):
        return HTTPException(status_code=503, detail="Overlay provider is not configured")
    if isinstance(exc, OverlayTimeoutError):
        return HTTPException(status_code=504, detail="Overlay provider timed out")
    if isinstance(exc, OverlayAuthenticationError):
        return HTTPException(status_code=502, detail="Overlay provider authentication failed")
    if isinstance(exc, (OverlayUnavailableError, OverlayUpstreamError, OverlayResponseError)):
        return HTTPException(status_code=502, detail="Overlay provider is unavailable")
    return HTTPException(status_code=502, detail="Overlay provider request failed")


@router.get(
    "/health",
    response_model=AgentHealthResponse,
    dependencies=[Depends(require_agent_scopes("health:read"))],
)
async def agent_health() -> AgentHealthResponse:
    return AgentHealthResponse(status="healthy")


@router.get(
    "/ready",
    response_model=AgentReadinessResponse,
    dependencies=[Depends(require_agent_scopes("health:read"))],
)
async def agent_readiness(
    response: Response,
    service: HealthService = Depends(get_agent_health_service),
) -> AgentReadinessResponse:
    ready, report = await service.readiness()
    response.status_code = status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE
    checks: dict[str, AgentReadinessCheck] = {}
    for name, raw_check in report.get("checks", {}).items():
        if not isinstance(raw_check, dict):
            continue
        raw_error = raw_check.get("error")
        if raw_error is None:
            safe_error = None
        elif isinstance(raw_error, str) and (
            raw_error in {"timeout", "not_configured"}
            or (raw_error.isidentifier() and len(raw_error) <= 64)
        ):
            safe_error = raw_error
        else:
            safe_error = "probe_failed"
        raw_status = raw_check.get("status")
        safe_status = (
            raw_status if isinstance(raw_status, str) and raw_status in {"up", "down", "unknown"}
            else "unknown"
        )
        checks[str(name)] = AgentReadinessCheck(
            status=safe_status,
            required=bool(raw_check.get("required", False)),
            error=safe_error,
            latency_ms=(
                float(raw_check["latency_ms"])
                if isinstance(raw_check.get("latency_ms"), (int, float))
                else None
            ),
        )
    return AgentReadinessResponse(
        status="ready" if ready else "not_ready",
        checks=checks,
    )


@router.get(
    "/nodes",
    response_model=list[AgentNodeResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_nodes(
    status_filter: Optional[NodeStatus] = Query(None, alias="status"),
    region: Optional[str] = Query(None, min_length=1, max_length=64),
    limit: int = Query(100, ge=1, le=1000),
    repository: NodeRepository = Depends(get_agent_node_repository),
) -> list[AgentNodeResponse]:
    filters = {}
    if status_filter is not None:
        filters["status"] = status_filter
    if region is not None:
        filters["region"] = region
    nodes = await repository.list(
        filters=filters,
        limit=limit,
        order_by="created_at",
        desc=True,
    )
    return [AgentNodeResponse.model_validate(node) for node in nodes]


@router.get(
    "/nodes/{node_id}",
    response_model=AgentNodeResponse,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def get_agent_node(
    node_id: str = Path(..., min_length=1, max_length=64),
    repository: NodeRepository = Depends(get_agent_node_repository),
) -> AgentNodeResponse:
    node = await repository.get_by_node_id(node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found")
    return AgentNodeResponse.model_validate(node)


@router.get(
    "/overlay/health",
    response_model=AgentOverlayHealthResponse,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def agent_overlay_health(
    service: OverlayService = Depends(get_agent_overlay_service),
) -> AgentOverlayHealthResponse:
    try:
        health = await service.health()
    except OverlayServiceError as exc:
        raise _overlay_http_error(exc) from None
    return AgentOverlayHealthResponse.model_validate(asdict(health))


@router.get(
    "/overlay/nodes",
    response_model=AgentOverlayNodeListResponse,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_overlay_nodes(
    service: OverlayService = Depends(get_agent_overlay_service),
) -> AgentOverlayNodeListResponse:
    try:
        nodes = await service.list_nodes()
    except OverlayServiceError as exc:
        raise _overlay_http_error(exc) from None
    sanitized = [AgentOverlayNodeResponse.model_validate(asdict(node)) for node in nodes]
    return AgentOverlayNodeListResponse(
        provider="headscale",
        count=len(sanitized),
        nodes=sanitized,
    )


@router.get(
    "/resource-pools",
    response_model=list[AgentResourcePoolResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_resource_pools(
    pool_type: Optional[ResourcePoolType] = None,
    enabled: Optional[bool] = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0, le=1_000_000),
    repository: ResourcePoolRepository = Depends(get_agent_resource_pool_repository),
) -> list[AgentResourcePoolResponse]:
    pools = await repository.list_pools(
        pool_type=pool_type.value if pool_type is not None else None,
        enabled=enabled,
        limit=limit,
        offset=offset,
    )
    return [AgentResourcePoolResponse.model_validate(pool) for pool in pools]


@router.get(
    "/transfers/overview",
    response_model=AgentTransferOverviewResponse,
    dependencies=[Depends(require_agent_scopes("transfer:read"))],
)
async def get_agent_transfer_overview(
    limit: int = Query(20, ge=1, le=100),
    service: TransferService = Depends(get_agent_transfer_service),
) -> AgentTransferOverviewResponse:
    overview = await service.get_overview(limit=limit)
    return AgentTransferOverviewResponse(
        metrics=AgentTransferMetrics.model_validate(overview.metrics),
        failures=[AgentTransferFailure.model_validate(item) for item in overview.failures],
        providers=[AgentTransferProvider.model_validate(item) for item in overview.providers],
        recent_requests=[
            AgentTransferRequest.model_validate(item) for item in overview.recent_requests
        ],
        recent_plans=[AgentTransferPlan.model_validate(item) for item in overview.recent_plans],
        recent_reports=[
            AgentTransferReport.model_validate(item) for item in overview.recent_reports
        ],
    )


@router.get(
    "/ingress",
    response_model=list[AgentIngressResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_ingresses(
    repository: IngressRepository = Depends(get_agent_ingress_repository),
) -> list[AgentIngressResponse]:
    ingresses = await repository.list_published()
    return [AgentIngressResponse.model_validate(ingress) for ingress in ingresses]


@router.get(
    "/decisions",
    response_model=list[AgentDecisionResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_decisions(
    decision_type: Optional[DecisionType] = None,
    limit: int = Query(50, ge=1, le=500),
    repository: DecisionRepository = Depends(get_agent_decision_repository),
) -> list[AgentDecisionResponse]:
    if decision_type is not None:
        decisions = await repository.list_by_type(decision_type, limit=limit)
    else:
        decisions = await repository.list(
            order_by="created_at",
            desc=True,
            limit=limit,
        )
    return [AgentDecisionResponse.model_validate(decision) for decision in decisions]


@router.get(
    "/network/identities",
    response_model=list[AgentNetworkIdentityResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_network_identities(
    node_id: Optional[str] = Query(None, min_length=1, max_length=64),
    limit: int = Query(500, ge=1, le=1000),
    repository: NetworkRepository = Depends(get_agent_network_repository),
) -> list[AgentNetworkIdentityResponse]:
    values = await repository.identities(node_id=node_id, limit=limit)
    return [AgentNetworkIdentityResponse.model_validate(item) for item in values]


@router.get(
    "/network/links",
    response_model=list[AgentNetworkLinkResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_network_links(
    source_node_id: Optional[str] = Query(None, min_length=1, max_length=64),
    limit: int = Query(1000, ge=1, le=5000),
    repository: NetworkRepository = Depends(get_agent_network_repository),
) -> list[AgentNetworkLinkResponse]:
    values = await repository.links(source_node_id=source_node_id, limit=limit)
    return [AgentNetworkLinkResponse.model_validate(item) for item in values]


@router.get(
    "/network/routes",
    response_model=list[AgentNetworkRouteResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_network_routes(
    state_filter: Optional[str] = Query(None, alias="state", max_length=16),
    limit: int = Query(500, ge=1, le=5000),
    repository: NetworkRepository = Depends(get_agent_network_repository),
) -> list[AgentNetworkRouteResponse]:
    values = await repository.routes(state=state_filter, limit=limit)
    return [AgentNetworkRouteResponse.model_validate(item) for item in values]


@router.get(
    "/network/relays",
    response_model=list[AgentRelayRegionResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_relay_regions(
    limit: int = Query(500, ge=1, le=1000),
    repository: NetworkRepository = Depends(get_agent_network_repository),
) -> list[AgentRelayRegionResponse]:
    return [
        AgentRelayRegionResponse.model_validate(item)
        for item in await repository.relays(limit=limit)
    ]


@router.get(
    "/network/services",
    response_model=list[AgentNetworkServiceResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_network_services(
    trust_domain: Optional[str] = Query(None, min_length=1, max_length=64),
    limit: int = Query(500, ge=1, le=1000),
    repository: NetworkRepository = Depends(get_agent_network_repository),
) -> list[AgentNetworkServiceResponse]:
    values = await repository.services(trust_domain=trust_domain, limit=limit)
    return [AgentNetworkServiceResponse.model_validate(item) for item in values]


@router.get(
    "/network/policies",
    response_model=list[AgentNetworkPolicyResponse],
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
async def list_agent_network_policies(
    limit: int = Query(100, ge=1, le=1000),
    repository: NetworkRepository = Depends(get_agent_network_repository),
) -> list[AgentNetworkPolicyResponse]:
    return [
        AgentNetworkPolicyResponse.model_validate(item)
        for item in await repository.policies(limit=limit)
    ]


@router.post(
    "/intents",
    response_model=AgentOperationResponse,
    status_code=202,
    dependencies=[
        Depends(require_agent_scopes("intent:propose")),
        Depends(enforce_agent_intent_rate_limit),
    ],
)
async def propose_agent_intent(
    payload: AgentIntentCreate,
    principal: AgentPrincipal = Depends(authenticate_agent_api_key),
    service: AgentOperationService = Depends(get_agent_operation_service),
) -> AgentOperationResponse:
    if payload.kind == AgentIntentKind.DIAGNOSIS:
        raise HTTPException(status_code=422, detail="Use the diagnosis endpoint for diagnosis intents")
    try:
        return await service.propose(principal.agent_id, payload)
    except AgentOperationBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from None
    except AgentOperationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post(
    "/diagnoses",
    response_model=AgentOperationResponse,
    status_code=202,
    dependencies=[
        Depends(require_agent_scopes("diagnosis:propose")),
        Depends(enforce_agent_intent_rate_limit),
    ],
)
async def propose_agent_diagnosis(
    payload: AgentIntentCreate,
    principal: AgentPrincipal = Depends(authenticate_agent_api_key),
    service: AgentOperationService = Depends(get_agent_operation_service),
) -> AgentOperationResponse:
    if payload.kind != AgentIntentKind.DIAGNOSIS:
        raise HTTPException(status_code=422, detail="Diagnosis endpoint only accepts diagnosis intents")
    try:
        return await service.propose(principal.agent_id, payload)
    except AgentOperationBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from None
    except AgentOperationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get(
    "/operations/{operation_id}",
    response_model=AgentOperationResponse,
    dependencies=[Depends(require_agent_scopes("operation:read"))],
)
async def get_agent_operation(
    operation_id: str = Path(..., min_length=1, max_length=64),
    principal: AgentPrincipal = Depends(authenticate_agent_api_key),
    service: AgentOperationService = Depends(get_agent_operation_service),
) -> AgentOperationResponse:
    try:
        return await service.get(operation_id, agent_id=principal.agent_id)
    except AgentOperationNotFound:
        raise HTTPException(status_code=404, detail="Agent operation not found") from None


# Keep the read contract friendly to clients that preserve the control-plane's
# historical trailing-slash collection paths. These aliases are deliberately
# hidden from the schema and remain GET-only.
router.add_api_route(
    "/nodes/",
    list_agent_nodes,
    methods=["GET"],
    response_model=list[AgentNodeResponse],
    include_in_schema=False,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
router.add_api_route(
    "/resource-pools/",
    list_agent_resource_pools,
    methods=["GET"],
    response_model=list[AgentResourcePoolResponse],
    include_in_schema=False,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
router.add_api_route(
    "/ingress/",
    list_agent_ingresses,
    methods=["GET"],
    response_model=list[AgentIngressResponse],
    include_in_schema=False,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
router.add_api_route(
    "/decisions/",
    list_agent_decisions,
    methods=["GET"],
    response_model=list[AgentDecisionResponse],
    include_in_schema=False,
    dependencies=[Depends(require_agent_scopes("network:read"))],
)
