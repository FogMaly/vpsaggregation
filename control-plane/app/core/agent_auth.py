"""Authentication, scope, and request-budget boundary for external Agents."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request, Response, Security, status
from fastapi.security import APIKeyHeader
from pydantic import SecretStr

from app.core.agent_api_config import agent_api_settings


AGENT_AUTHENTICATION_ERROR = "Invalid or missing Agent credentials"
AGENT_AUTHORIZATION_ERROR = "Agent credential does not grant the required scope"
ALLOWED_AGENT_SCOPES = frozenset(
    {
        "health:read",
        "network:read",
        "transfer:read",
        "operation:read",
        "diagnosis:propose",
        "intent:propose",
    }
)
logger = logging.getLogger("vpsaggregation.agent_api.audit")


@dataclass(frozen=True)
class AgentPrincipal:
    agent_id: str
    credential_id: str
    owner: str
    audience: str
    scopes: frozenset[str]


@dataclass(frozen=True)
class AgentCredential:
    credential_id: str
    agent_id: str
    owner: str
    audience: str
    scopes: frozenset[str]
    key_sha256: str
    expires_at: datetime | None
    status: str


class AgentCredentialConfigurationError(ValueError):
    pass


agent_api_key_header = APIKeyHeader(
    name=agent_api_settings.key_header,
    scheme_name="ScopedAgentAPIKey",
    auto_error=False,
)


def _secret_value(value: SecretStr | str | None) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value or "")


def _configured_agent_keys() -> set[str]:
    raw = agent_api_settings.keys
    value = _secret_value(raw)
    return {key.strip() for key in value.split(",") if key.strip()}


def _parse_expiry(value: object) -> datetime | None:
    if value in {None, ""}:
        return None
    if not isinstance(value, str):
        raise AgentCredentialConfigurationError("Agent credential expiry must be an ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise AgentCredentialConfigurationError("Agent credential expiry is invalid") from None
    if parsed.tzinfo is None:
        raise AgentCredentialConfigurationError("Agent credential expiry must include a timezone")
    return parsed.astimezone(timezone.utc)


def parse_agent_credentials(
    raw: SecretStr | str | None = None,
    *,
    audience: str | None = None,
) -> list[AgentCredential]:
    """Parse a digest-only credential registry with stable Agent identities."""
    value = _secret_value(agent_api_settings.clients if raw is None else raw).strip()
    expected_audience = audience or agent_api_settings.audience
    if not value:
        return []
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        raise AgentCredentialConfigurationError("Agent credential registry is not valid JSON") from None
    if not isinstance(payload, list) or not 1 <= len(payload) <= 1_000:
        raise AgentCredentialConfigurationError("Agent credential registry must be a bounded list")

    credentials: list[AgentCredential] = []
    ids: set[str] = set()
    digests: set[str] = set()
    identifier = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{2,127}$")
    for raw_item in payload:
        if not isinstance(raw_item, dict) or set(raw_item) - {
            "credential_id",
            "agent_id",
            "owner",
            "audience",
            "scopes",
            "key_sha256",
            "expires_at",
            "status",
        }:
            raise AgentCredentialConfigurationError("Agent credential contains unsupported fields")
        credential_id = raw_item.get("credential_id")
        agent_id = raw_item.get("agent_id")
        owner = raw_item.get("owner")
        audience = raw_item.get("audience")
        scopes = raw_item.get("scopes")
        digest = raw_item.get("key_sha256")
        credential_status = raw_item.get("status", "active")
        if not all(
            isinstance(item, str) and identifier.fullmatch(item)
            for item in (credential_id, agent_id, owner, audience)
        ):
            raise AgentCredentialConfigurationError("Agent identity metadata is invalid")
        if credential_id in ids:
            raise AgentCredentialConfigurationError("Agent credential IDs must be unique")
        ids.add(credential_id)
        if audience != expected_audience:
            raise AgentCredentialConfigurationError("Agent credential audience does not match")
        if (
            not isinstance(scopes, list)
            or not scopes
            or len(scopes) > len(ALLOWED_AGENT_SCOPES)
            or any(not isinstance(scope, str) or scope not in ALLOWED_AGENT_SCOPES for scope in scopes)
        ):
            raise AgentCredentialConfigurationError("Agent credential scopes are invalid")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise AgentCredentialConfigurationError("Agent credential key_sha256 is invalid")
        if digest in digests:
            raise AgentCredentialConfigurationError(
                "Agent credential key_sha256 values must be unique"
            )
        digests.add(digest)
        if credential_status not in {"active", "disabled", "revoked"}:
            raise AgentCredentialConfigurationError("Agent credential status is invalid")
        credentials.append(
            AgentCredential(
                credential_id=credential_id,
                agent_id=agent_id,
                owner=owner,
                audience=audience,
                scopes=frozenset(scopes),
                key_sha256=digest,
                expires_at=_parse_expiry(raw_item.get("expires_at")),
                status=credential_status,
            )
        )
    return credentials


def _legacy_credentials() -> list[AgentCredential]:
    return [
        AgentCredential(
            credential_id=f"legacy_{hashlib.sha256(key.encode()).hexdigest()[:16]}",
            agent_id=f"agent_{hashlib.sha256(key.encode()).hexdigest()[:16]}",
            owner="legacy-unscoped-owner",
            audience=agent_api_settings.audience,
            scopes=ALLOWED_AGENT_SCOPES,
            key_sha256=hashlib.sha256(key.encode()).hexdigest(),
            expires_at=None,
            status="active",
        )
        for key in _configured_agent_keys()
    ]


def configured_agent_credentials() -> list[AgentCredential]:
    return parse_agent_credentials() + _legacy_credentials()


class _AgentRateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def consume(self, key: str, *, limit: int, window_seconds: float) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            events = self._events[key]
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= limit:
                return False
            events.append(now)
            if len(self._events) > 20_000:
                for stale_key in list(self._events)[:1_000]:
                    if not self._events[stale_key] or self._events[stale_key][-1] <= cutoff:
                        self._events.pop(stale_key, None)
            return True


_rate_limiter = _AgentRateLimiter()


async def authenticate_agent_api_key(
    request: Request,
    response: Response,
    api_key: Optional[str] = Security(agent_api_key_header),
) -> AgentPrincipal:
    """Require an independent key that cannot authorize administrator APIs."""
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"

    try:
        credentials = configured_agent_credentials()
    except AgentCredentialConfigurationError:
        credentials = []
    supplied_digest = hashlib.sha256((api_key or "").encode()).hexdigest()
    matched: AgentCredential | None = None
    for credential in credentials:
        if hmac.compare_digest(supplied_digest, credential.key_sha256):
            matched = credential
    now = datetime.now(timezone.utc)
    if (
        not agent_api_settings.enabled
        or not api_key
        or matched is None
        or matched.status != "active"
        or (matched.expires_at is not None and matched.expires_at <= now)
    ):
        logger.warning(
            "agent_api_authentication_failed source=%s path=%s",
            request.client.host if request.client else "unknown",
            request.url.path,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=AGENT_AUTHENTICATION_ERROR,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    principal = AgentPrincipal(
        agent_id=matched.agent_id,
        credential_id=matched.credential_id,
        owner=matched.owner,
        audience=matched.audience,
        scopes=matched.scopes,
    )
    request.state.agent_principal = principal
    logger.info(
        "agent_api_authenticated agent_id=%s credential_id=%s owner=%s source=%s path=%s",
        principal.agent_id,
        principal.credential_id,
        principal.owner,
        request.client.host if request.client else "unknown",
        request.url.path,
    )
    return principal


async def enforce_agent_rate_limit(
    request: Request,
    principal: AgentPrincipal = Depends(authenticate_agent_api_key),
) -> AgentPrincipal:
    source = request.client.host if request.client else "unknown"
    key = f"{principal.credential_id}:{source}"
    if not await _rate_limiter.consume(
        key,
        limit=agent_api_settings.requests_per_minute,
        window_seconds=60,
    ):
        logger.warning(
            "agent_api_rate_limited agent_id=%s credential_id=%s source=%s",
            principal.agent_id,
            principal.credential_id,
            source,
        )
        raise HTTPException(status_code=429, detail="Agent request rate limit exceeded")
    return principal


async def enforce_agent_intent_rate_limit(
    request: Request,
    principal: AgentPrincipal = Depends(authenticate_agent_api_key),
) -> AgentPrincipal:
    """Apply a separate budget to write-like intent proposals."""
    source = request.client.host if request.client else "unknown"
    key = f"{principal.credential_id}:{source}:intent"
    if not await _rate_limiter.consume(
        key,
        limit=agent_api_settings.intents_per_hour,
        window_seconds=3600,
    ):
        logger.warning(
            "agent_api_intent_rate_limited agent_id=%s credential_id=%s source=%s",
            principal.agent_id,
            principal.credential_id,
            source,
        )
        raise HTTPException(status_code=429, detail="Agent intent rate limit exceeded")
    return principal


def require_agent_scopes(*required: str):
    if not required or any(scope not in ALLOWED_AGENT_SCOPES for scope in required):
        raise ValueError("required Agent scopes are invalid")

    async def dependency(
        request: Request,
        principal: AgentPrincipal = Depends(authenticate_agent_api_key),
    ) -> AgentPrincipal:
        if not set(required).issubset(principal.scopes):
            logger.warning(
                "agent_api_scope_denied agent_id=%s credential_id=%s source=%s path=%s",
                principal.agent_id,
                principal.credential_id,
                request.client.host if request.client else "unknown",
                request.url.path,
            )
            raise HTTPException(status_code=403, detail=AGENT_AUTHORIZATION_ERROR)
        return principal

    return dependency
