"""Simplified single-admin JWT/Cookie + API key authentication utilities."""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

import jwt
from fastapi import Cookie, Depends, Header, HTTPException, Request, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db


AUTHENTICATION_ERROR = "Invalid or missing credentials"
AUTHORIZATION_ERROR = "Node access denied"
OPEN_AUTH_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "testing"})
ADMIN_BROWSER_COOKIE_NAME = "vpsagg_admin_session"
ADMIN_TOKEN_ISSUER = "vpsaggregation-control-plane"
ADMIN_TOKEN_AUDIENCE = "vpsaggregation-admin"
_FALLBACK_DEV_SECRET = "vpsaggregation-local-dev-secret-key-not-for-prod"


class TokenPayload(BaseModel):
    """JWT token payload for single-admin sessions."""

    sub: str
    exp: datetime
    iat: datetime
    scope: str = "admin"
    jti: Optional[str] = None
    account_id: Optional[int] = None
    role: str = "platform_admin"
    auth_version: int = 1
    iss: Optional[str] = None
    aud: Optional[str] = None


class AuthError(Exception):
    """Authentication error."""


@dataclass(frozen=True)
class AdminPrincipal:
    actor_id: str
    auth_method: str
    account_id: int | None = None
    username: str | None = None
    role: str = "platform_admin"
    permissions: frozenset[str] = frozenset()
    session_id: str | None = None
    mfa: bool = False
    step_up: bool = False
    issued_at: datetime | None = None
    expires_at: datetime | None = None


def _signing_secret() -> str:
    secret = settings.api.secret_key.strip()
    if secret:
        return secret
    if allow_unconfigured_auth():
        return _FALLBACK_DEV_SECRET
    raise AuthError("CP_API_SECRET_KEY is not configured")


def create_api_key() -> str:
    return secrets.token_urlsafe(32)


def verify_api_key(api_key: str, valid_keys: set[str]) -> bool:
    matched = False
    for valid_key in valid_keys:
        matched |= secrets.compare_digest(api_key, valid_key)
    return matched


def _parse_keys(raw: str) -> set[str]:
    return {key.strip() for key in raw.split(",") if key.strip()}


def _admin_keys() -> set[str]:
    return _parse_keys(settings.api.api_keys)


def configured_admin_api_keys() -> set[str]:
    return _admin_keys()


def verify_admin_api_key(api_key: str) -> bool:
    return verify_api_key(api_key, _admin_keys())


def _configured_node_keys() -> tuple[set[str], dict[str, str]]:
    global_keys: set[str] = set()
    scoped_keys: dict[str, str] = {}
    for entry in _parse_keys(settings.api.node_api_keys):
        node_id, separator, secret = entry.partition(":")
        if separator:
            cleaned_node_id = node_id.strip()
            cleaned_secret = secret.strip()
            if cleaned_node_id and cleaned_secret:
                scoped_keys[cleaned_secret] = cleaned_node_id
        else:
            global_keys.add(entry)
    return global_keys, scoped_keys


def _node_keys() -> set[str]:
    global_keys, _ = _configured_node_keys()
    return global_keys


def node_id_for_api_key(api_key: str) -> Optional[str]:
    _, scoped_keys = _configured_node_keys()
    matched_node_id: Optional[str] = None
    for secret, node_id in scoped_keys.items():
        if secrets.compare_digest(api_key, secret):
            matched_node_id = node_id
    return matched_node_id


def allow_unconfigured_auth() -> bool:
    return settings.environment.strip().lower() in OPEN_AUTH_ENVIRONMENTS


def authentication_error() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=AUTHENTICATION_ERROR,
        headers={"WWW-Authenticate": "Bearer"},
    )


def admin_authorization_value(
    authorization: Optional[str] = None,
    browser_session: Optional[str] = None,
) -> Optional[str]:
    if authorization and authorization.strip():
        return authorization.strip()
    if browser_session and browser_session.strip():
        return f"Bearer {browser_session.strip()}"
    return None


def create_jwt_token(
    subject: str,
    *,
    account_id: int | None = None,
    auth_version: int = 1,
    expires_delta: Optional[timedelta] = None,
    scope: str = "admin",
) -> tuple[str, TokenPayload]:
    now = datetime.now(timezone.utc)
    delta = expires_delta or timedelta(hours=settings.api.session_hours)
    exp = now + delta
    jti = secrets.token_hex(16)
    payload_dict = {
        "sub": subject,
        "iat": now,
        "exp": exp,
        "scope": scope,
        "jti": jti,
        "account_id": account_id,
        "role": "platform_admin",
        "auth_version": auth_version,
        "iss": ADMIN_TOKEN_ISSUER,
        "aud": ADMIN_TOKEN_AUDIENCE,
    }
    token = jwt.encode(payload_dict, _signing_secret(), algorithm="HS256")
    return token, TokenPayload(**payload_dict)


def decode_jwt_token(token: str) -> TokenPayload:
    try:
        raw = jwt.decode(
            token,
            _signing_secret(),
            algorithms=["HS256"],
            audience=ADMIN_TOKEN_AUDIENCE,
            issuer=ADMIN_TOKEN_ISSUER,
        )
        return TokenPayload(**raw)
    except (jwt.PyJWTError, ValidationError, AuthError) as exc:
        raise AuthError(f"Invalid token: {exc}") from None


def _extract_bearer(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def admin_session_payload(authorization: Optional[str]) -> Optional[TokenPayload]:
    token = _extract_bearer(authorization)
    if not token:
        return None
    try:
        payload = decode_jwt_token(token)
    except AuthError:
        return None
    if payload.scope != "admin":
        return None
    return payload


def admin_session_payload_from_request(
    request: Request,
    authorization: Optional[str] = None,
) -> Optional[TokenPayload]:
    auth_header = authorization or request.headers.get("Authorization")
    payload = admin_session_payload(auth_header)
    if payload is not None:
        return payload
    cookie_token = request.cookies.get(ADMIN_BROWSER_COOKIE_NAME)
    if not cookie_token:
        return None
    return admin_session_payload(f"Bearer {cookie_token}")


api_key_header = APIKeyHeader(
    name=settings.api.api_key_header,
    scheme_name="AdminAPIKey",
    auto_error=False,
)


async def resolve_admin_principal(
    *,
    api_key: Optional[str],
    authorization: Optional[str],
    session_cookie: Optional[str] = None,
    session: AsyncSession | None = None,
) -> AdminPrincipal:
    from app.core.rbac import ALL_ADMIN_PERMISSIONS

    if api_key:
        if verify_admin_api_key(api_key):
            return AdminPrincipal(
                actor_id="admin:api_key",
                auth_method="api_key",
                username="api_key",
                role="platform_admin",
                permissions=ALL_ADMIN_PERMISSIONS,
            )
        raise authentication_error()

    bearer = authorization or (f"Bearer {session_cookie}" if session_cookie else None)
    payload = admin_session_payload(bearer)
    if payload is not None:
        if payload.jti:
            from app.core.token_revocation import is_token_revoked

            if await is_token_revoked(payload.jti):
                raise authentication_error()
        if session is not None and payload.account_id is not None:
            from app.models.admin import AdminAccountORM

            account = (
                await session.execute(
                    select(AdminAccountORM).where(AdminAccountORM.id == payload.account_id)
                )
            ).scalar_one_or_none()
            if (
                account is None
                or not account.is_active
                or int(account.auth_version) != int(payload.auth_version)
            ):
                raise authentication_error()
            username = account.username
        else:
            username = payload.sub
        return AdminPrincipal(
            actor_id=f"admin:{username}",
            auth_method="cookie" if (not authorization and session_cookie) else "jwt",
            account_id=payload.account_id,
            username=username,
            role="platform_admin",
            permissions=ALL_ADMIN_PERMISSIONS,
            session_id=payload.jti,
            issued_at=payload.iat,
            expires_at=payload.exp,
        )

    if not _admin_keys() and allow_unconfigured_auth():
        # In local/dev/test mode with no initialized admin account and no API keys,
        # allow open access so local scripts/tests can run smoothly.
        if session is not None:
            from app.models.admin import AdminAccountORM

            existing = (
                await session.execute(select(AdminAccountORM.id).limit(1))
            ).scalar_one_or_none()
            if existing is not None:
                raise authentication_error()
        return AdminPrincipal(
            actor_id="admin:development",
            auth_method="development",
            username="dev",
            role="platform_admin",
            permissions=ALL_ADMIN_PERMISSIONS,
        )

    raise authentication_error()


async def get_authenticated_admin_principal(
    api_key: Optional[str] = Security(api_key_header),
    authorization: Annotated[Optional[str], Header(alias="Authorization")] = None,
    session_cookie: Annotated[Optional[str], Cookie(alias=ADMIN_BROWSER_COOKIE_NAME)] = None,
    db: AsyncSession = Depends(get_db),
) -> AdminPrincipal:
    return await resolve_admin_principal(
        api_key=api_key,
        authorization=authorization,
        session_cookie=session_cookie,
        session=db,
    )


get_admin_principal = get_authenticated_admin_principal


async def authenticate_api_key(
    principal: AdminPrincipal = Depends(get_authenticated_admin_principal),
) -> bool:
    return principal is not None


async def authenticate_node_registration_caller(
    api_key: Optional[str] = Security(api_key_header),
    authorization: Annotated[Optional[str], Header(alias="Authorization")] = None,
    session_cookie: Annotated[Optional[str], Cookie(alias=ADMIN_BROWSER_COOKIE_NAME)] = None,
    db: AsyncSession = Depends(get_db),
) -> bool:
    """Authenticate node registration and return True ONLY when caller is an Admin.

    Shared enrollment keys (`CP_API_NODE_API_KEYS`) authenticate registration
    successfully (returning False) but MUST NOT be allowed to self-grant
    privileged authorization tags such as `allow_cn_egress` or `upload_provider`.
    """
    if api_key:
        if verify_admin_api_key(api_key):
            return True
        if verify_api_key(api_key, _node_keys()):
            return False
        if node_id_for_api_key(api_key) is not None:
            return False
        raise authentication_error()

    bearer = authorization or (f"Bearer {session_cookie}" if session_cookie else None)
    if admin_session_payload(bearer) is not None:
        await resolve_admin_principal(
            api_key=None,
            authorization=bearer,
            session=db,
        )
        return True

    if not _admin_keys() and not _node_keys() and allow_unconfigured_auth():
        return False

    raise authentication_error()


async def authenticate_node_api_key(
    api_key: Optional[str] = Security(api_key_header),
    authorization: Annotated[Optional[str], Header(alias="Authorization")] = None,
    session_cookie: Annotated[Optional[str], Cookie(alias=ADMIN_BROWSER_COOKIE_NAME)] = None,
    db: AsyncSession = Depends(get_db),
) -> bool:
    """Authenticate node enrollment requests using enrollment key (CP_API_NODE_API_KEYS) or admin auth."""
    if api_key:
        if verify_api_key(api_key, _node_keys()) or verify_admin_api_key(api_key):
            return True
        if node_id_for_api_key(api_key) is not None:
            return True
        raise authentication_error()

    bearer = authorization or (f"Bearer {session_cookie}" if session_cookie else None)
    if admin_session_payload(bearer) is not None:
        await resolve_admin_principal(
            api_key=None,
            authorization=bearer,
            session=db,
        )
        return True

    if not _admin_keys() and not _node_keys() and allow_unconfigured_auth():
        return True

    raise authentication_error()


async def get_current_user(
    principal: AdminPrincipal = Depends(get_authenticated_admin_principal),
) -> AdminPrincipal:
    return principal
