"""Administrator-only Headscale overlay control routes."""
from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator

from app.core.auth import AdminPrincipal
from app.core.rbac import (
    PERMISSION_NETWORK_READ,
    PERMISSION_NETWORK_WRITE,
    require_permissions,
)
from app.services.overlay_service import (
    CreatedPreAuthKey,
    OverlayAuthenticationError,
    OverlayConfigurationError,
    OverlayDisabledError,
    OverlayHealth,
    OverlayNode,
    OverlayResponseError,
    OverlayService,
    OverlayServiceError,
    OverlayTimeoutError,
    OverlayUnavailableError,
    OverlayUpstreamError,
)


router = APIRouter(
    prefix="/overlay",
    tags=["overlay"],
)

UserID = Annotated[int, Field(strict=True, ge=1, le=(2**64) - 1)]
AclTag = Annotated[
    str,
    StringConstraints(
        strict=True,
        strip_whitespace=True,
        min_length=5,
        max_length=68,
        pattern=r"^tag:[A-Za-z][A-Za-z0-9-]{0,63}$",
    ),
]
ExpirationSeconds = Annotated[
    int,
    Field(
        strict=True,
        ge=OverlayService.MIN_EXPIRATION_SECONDS,
        le=OverlayService.MAX_EXPIRATION_SECONDS,
    ),
]


class PreAuthKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UserID
    expiration_seconds: ExpirationSeconds = 900
    reusable: StrictBool = False
    ephemeral: StrictBool = False
    acl_tags: list[AclTag] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def reject_duplicate_tags(self) -> "PreAuthKeyCreate":
        if len(self.acl_tags) != len(set(self.acl_tags)):
            raise ValueError("acl_tags must not contain duplicates")
        return self


class OverlayHealthResponse(BaseModel):
    provider: str
    status: str


class OverlayNodeResponse(BaseModel):
    id: str | None
    name: str
    given_name: str | None
    user_id: str | None
    user: str | None
    ip_addresses: list[str]
    online: bool
    last_seen: str | None
    expiry: str | None
    created_at: str | None
    tags: list[str]
    approved_routes: list[str] = Field(default_factory=list)
    available_routes: list[str] = Field(default_factory=list)
    subnet_routes: list[str] = Field(default_factory=list)


class OverlayNodeListResponse(BaseModel):
    provider: str
    count: int
    nodes: list[OverlayNodeResponse]


class PreAuthKeyResponse(BaseModel):
    provider: str
    id: str | None
    key: str = Field(description="Enrollment key returned once; do not log or persist it")
    user_id: int
    reusable: bool
    ephemeral: bool
    expiration: str
    acl_tags: list[str]


def get_overlay_service() -> OverlayService:
    return OverlayService()


def _safe_http_error(exc: OverlayServiceError) -> HTTPException:
    if isinstance(exc, OverlayDisabledError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Overlay provider is disabled",
        )
    if isinstance(exc, OverlayConfigurationError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Overlay provider is not configured",
        )
    if isinstance(exc, OverlayTimeoutError):
        return HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Overlay provider timed out",
        )
    if isinstance(exc, OverlayAuthenticationError):
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Overlay provider authentication failed",
        )
    if isinstance(exc, (OverlayUnavailableError, OverlayUpstreamError, OverlayResponseError)):
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Overlay provider is unavailable",
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Overlay provider request failed",
    )


@router.get("/health", response_model=OverlayHealthResponse)
async def overlay_health(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: OverlayService = Depends(get_overlay_service),
) -> OverlayHealth:
    try:
        return await service.health()
    except OverlayServiceError as exc:
        raise _safe_http_error(exc) from None


@router.get("/nodes", response_model=OverlayNodeListResponse)
async def list_overlay_nodes(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: OverlayService = Depends(get_overlay_service),
) -> dict:
    try:
        nodes: list[OverlayNode] = await service.list_nodes()
    except OverlayServiceError as exc:
        raise _safe_http_error(exc) from None
    return {
        "provider": "headscale",
        "count": len(nodes),
        "nodes": [asdict(node) for node in nodes],
    }


@router.post(
    "/preauth-keys",
    response_model=PreAuthKeyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_overlay_preauth_key(
    payload: PreAuthKeyCreate,
    response: Response,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: OverlayService = Depends(get_overlay_service),
) -> CreatedPreAuthKey:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await service.create_preauth_key(
            user_id=payload.user_id,
            expiration_seconds=payload.expiration_seconds,
            reusable=payload.reusable,
            ephemeral=payload.ephemeral,
            acl_tags=payload.acl_tags,
        )
    except OverlayServiceError as exc:
        raise _safe_http_error(exc) from None
