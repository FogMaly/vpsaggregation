"""Hardened single-admin authentication endpoints with multi-bucket anti-brute-force and JWT revocation."""
from __future__ import annotations

import ipaddress
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_login_rate_limit import AdminLoginRateLimiter
from app.core.auth import (
    ADMIN_BROWSER_COOKIE_NAME,
    AdminPrincipal,
    admin_session_payload_from_request,
    get_authenticated_admin_principal,
)
from app.core.config import settings
from app.core.db import get_db
from app.core.token_revocation import revoke_token
from app.models.admin import (
    AdminAuthStatusResponse,
    AdminInitializeRequest,
    AdminLoginRequest,
    AdminPasswordChangeRequest,
    AdminPasswordChangeResponse,
    AdminSessionResponse,
    AdminTokenResponse,
)
from app.services.admin_auth_service import (
    AdminAlreadyInitializedError,
    AdminAuthService,
    AdminLoginError,
    AdminPasswordChangeError,
)


router = APIRouter(prefix="/auth", tags=["authentication"])
_login_limiter = AdminLoginRateLimiter()


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _cookie_secure(request: Request) -> bool:
    raw_proto = request.headers.get("x-forwarded-proto") or request.url.scheme or ""
    proto = raw_proto.split(",", 1)[0].strip().lower()
    return proto == "https"


def _set_session_cookie(request: Request, response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        key=ADMIN_BROWSER_COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="strict",
        path="/",
    )


def _clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(
        key=ADMIN_BROWSER_COOKIE_NAME,
        httponly=True,
        secure=_cookie_secure(request),
        samesite="strict",
        path="/",
    )


def _is_loopback_host(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in {"localhost"}


def _parse_valid_ip(candidate: str | None) -> str | None:
    if not candidate:
        return None
    cleaned = candidate.strip()
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return None


def _client_ip(request: Request) -> str:
    """Resolve client IP safely without trusting spoofable leftmost X-Forwarded-For values."""
    direct_host = request.client.host if request.client and request.client.host else "unknown"
    if settings.api.proxy_headers and _is_loopback_host(direct_host):
        real_ip = _parse_valid_ip(request.headers.get("x-real-ip"))
        if real_ip:
            return real_ip
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            # Take the rightmost non-loopback hop added by our trusted local reverse proxy
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            for hop in reversed(hops):
                parsed = _parse_valid_ip(hop)
                if parsed and not _is_loopback_host(parsed):
                    return parsed
    return _parse_valid_ip(direct_host) or direct_host


def _login_buckets(request: Request, username: str) -> list[tuple[str, int, int]]:
    ip = _client_ip(request)
    normalized_user = username.strip().lower()
    limit = max(settings.api.login_failure_limit, 1)
    window = max(settings.api.login_failure_window_seconds, 1)
    account_limit = max(limit * 2, 15)
    return [
        (f"ip:{ip}", limit, window),
        (f"ip_user:{ip}:{normalized_user}", limit, window),
        (f"account:{normalized_user}", account_limit, window),
    ]


@router.get("/status", response_model=AdminAuthStatusResponse)
async def auth_status(response: Response, db: AsyncSession = Depends(get_db)):
    _set_no_store_headers(response)
    return await AdminAuthService(db).get_status()


@router.post("/initialize", response_model=AdminTokenResponse, status_code=status.HTTP_201_CREATED)
async def initialize_admin(
    payload: AdminInitializeRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    _set_no_store_headers(response)
    init_key = f"init_ip:{_client_ip(request)}"
    window = max(settings.api.login_failure_window_seconds, 1)
    if await _login_limiter.blocked(init_key, limit=5, window_seconds=window):
        retry_after = await _login_limiter.retry_after(init_key, window_seconds=window)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many initialization attempts; try again later",
            headers={
                "Retry-After": str(retry_after),
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )
    try:
        result = await AdminAuthService(db).initialize_admin(payload)
    except AdminAlreadyInitializedError as exc:
        await _login_limiter.fail(init_key, limit=5, window_seconds=window)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    await _login_limiter.clear(init_key)
    if result.access_token:
        _set_session_cookie(request, response, result.access_token, result.expires_in)
    return result


@router.post("/login", response_model=AdminTokenResponse)
@router.post("/login/password", response_model=AdminTokenResponse, include_in_schema=False)
async def login_admin(
    payload: AdminLoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    _set_no_store_headers(response)
    buckets = _login_buckets(request, payload.username)
    is_blocked, retry_after = await _login_limiter.blocked_any(buckets)
    if is_blocked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts; try again later",
            headers={
                "Retry-After": str(max(retry_after, 1)),
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )

    try:
        result = await AdminAuthService(db).login(payload)
    except AdminLoginError as exc:
        await _login_limiter.fail_all(buckets)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        ) from None

    await _login_limiter.clear_all([key for key, _limit, _window in buckets])
    if result.access_token:
        _set_session_cookie(request, response, result.access_token, result.expires_in)
    return result


@router.get("/session", response_model=AdminSessionResponse)
async def admin_session(
    response: Response,
    principal: AdminPrincipal = Depends(get_authenticated_admin_principal),
):
    _set_no_store_headers(response)
    return AdminSessionResponse(
        authenticated=True,
        username=principal.username or principal.actor_id,
        role=principal.role,
        auth_method=principal.auth_method,
        session_id=principal.session_id,
        issued_at=principal.issued_at,
        expires_at=principal.expires_at,
    )


@router.post("/change-password", response_model=AdminPasswordChangeResponse)
async def change_admin_password(
    payload: AdminPasswordChangeRequest,
    request: Request,
    response: Response,
    principal: AdminPrincipal = Depends(get_authenticated_admin_principal),
    db: AsyncSession = Depends(get_db),
):
    _set_no_store_headers(response)
    pw_key = f"pw_change:{_client_ip(request)}:{(principal.username or principal.actor_id).lower()}"
    window = max(settings.api.login_failure_window_seconds, 1)
    if await _login_limiter.blocked(pw_key, limit=5, window_seconds=window):
        retry_after = await _login_limiter.retry_after(pw_key, window_seconds=window)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password change attempts; try again later",
            headers={
                "Retry-After": str(retry_after),
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )
    try:
        result = await AdminAuthService(db).change_password(
            account_id=principal.account_id,
            username=principal.username,
            payload=payload,
        )
    except AdminPasswordChangeError as exc:
        await _login_limiter.fail(pw_key, limit=5, window_seconds=window)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    await _login_limiter.clear(pw_key)
    token_payload = admin_session_payload_from_request(request)
    if token_payload and token_payload.jti:
        remaining = max(1, int((token_payload.exp - datetime.now(timezone.utc)).total_seconds()))
        await revoke_token(token_payload.jti, remaining)
    _clear_session_cookie(request, response)
    return result


@router.post("/logout")
async def logout_admin(request: Request, response: Response):
    _set_no_store_headers(response)
    token_payload = admin_session_payload_from_request(request)
    if token_payload and token_payload.jti:
        remaining = max(1, int((token_payload.exp - datetime.now(timezone.utc)).total_seconds()))
        await revoke_token(token_payload.jti, remaining)
    _clear_session_cookie(request, response)
    return {"logged_out": True}
