"""
Authentication and authorization utilities.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

from app.core.config import settings


class TokenPayload(BaseModel):
    """JWT token payload."""
    sub: str
    exp: datetime
    iat: datetime


class AuthError(Exception):
    """Authentication error."""
    pass


def create_api_key() -> str:
    """Generate a secure API key."""
    return secrets.token_urlsafe(32)


def verify_api_key(api_key: str, valid_keys: set[str]) -> bool:
    """Verify API key against valid keys."""
    return api_key in valid_keys


def create_jwt_token(
    subject: str,
    expires_delta: timedelta = timedelta(hours=24),
) -> str:
    """Create a JWT token."""
    now = datetime.now(timezone.utc)
    payload = TokenPayload(
        sub=subject,
        exp=now + expires_delta,
        iat=now,
    )
    return jwt.encode(
        payload.model_dump(),
        settings.api.secret_key,
        algorithm="HS256",
    )


def decode_jwt_token(token: str) -> TokenPayload:
    """Decode and validate JWT token."""
    try:
        payload = jwt.decode(
            token,
            settings.api.secret_key,
            algorithms=["HS256"],
        )
        return TokenPayload(**payload)
    except jwt.InvalidTokenError as e:
        raise AuthError(f"Invalid token: {e}")


api_key_header = APIKeyHeader(name=settings.api.api_key_header, auto_error=False)


async def authenticate_api_key(
    api_key: Optional[str] = Security(api_key_header),
) -> bool:
    """
    Dependency for API key authentication.
    In production, check against database or cache.
    """
    if api_key is None:
        raise HTTPException(status_code=401, detail="Missing API key")

    # TODO: Check against database/redis
    valid_keys = {}
    if api_key not in valid_keys:
        raise HTTPException(status_code=401, detail="Invalid API key")

    return True


async def get_current_user(
    token: Optional[str] = Security(api_key_header),
) -> str:
    """Get current user from JWT token."""
    if token is None:
        raise HTTPException(status_code=401, detail="Missing token")

    try:
        payload = decode_jwt_token(token)
        return payload.sub
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
