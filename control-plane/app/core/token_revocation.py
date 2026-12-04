"""Server-side JWT revocation store backed by Redis with bounded local fallback."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict

from app.core.cache import CacheClient
from app.core.config import LOCAL_ENVIRONMENTS, settings

logger = logging.getLogger(__name__)

REVOCATION_KEY_PREFIX = "vpsagg:auth:revoked:"
MAX_LOCAL_REVOKED = 4096

_local_revoked: OrderedDict[str, float] = OrderedDict()
_local_lock = asyncio.Lock()


def _redis_enabled() -> bool:
    env = settings.environment.strip().lower()
    return env not in LOCAL_ENVIRONMENTS and CacheClient.is_configured()


def _redis_key(jti: str) -> str:
    digest = hashlib.sha256(jti.encode("utf-8", errors="replace")).hexdigest()
    return f"{REVOCATION_KEY_PREFIX}{digest}"


def _prune_local_locked(now: float) -> None:
    expired = [k for k, exp in _local_revoked.items() if exp <= now]
    for k in expired:
        _local_revoked.pop(k, None)
    while len(_local_revoked) >= MAX_LOCAL_REVOKED:
        _local_revoked.popitem(last=False)


async def revoke_token(jti: str, ttl_seconds: int) -> None:
    """Mark a JWT ID as revoked until its original expiry."""
    cleaned = (jti or "").strip()
    if not cleaned:
        return
    ttl = max(int(ttl_seconds), 1)
    if _redis_enabled():
        try:
            await CacheClient.set(_redis_key(cleaned), "1", ttl_seconds=ttl)
            return
        except Exception:
            logger.warning("Failed to record revoked JWT in Redis", exc_info=True)
            # Also record locally in-process as defense-in-depth
    now = time.monotonic()
    async with _local_lock:
        _prune_local_locked(now)
        _local_revoked[cleaned] = now + ttl
        _local_revoked.move_to_end(cleaned)


async def is_token_revoked(jti: str) -> bool:
    """Return True if the JWT ID has been revoked (fails closed on Redis outage in production)."""
    cleaned = (jti or "").strip()
    if not cleaned:
        return False

    now = time.monotonic()
    async with _local_lock:
        exp = _local_revoked.get(cleaned)
        if exp is not None:
            if exp > now:
                return True
            _local_revoked.pop(cleaned, None)

    if _redis_enabled():
        try:
            return await CacheClient.exists(_redis_key(cleaned))
        except Exception:
            logger.warning(
                "Redis revocation lookup failed in non-local environment; failing closed",
                exc_info=True,
            )
            return True
    return False


async def clear_local_revocations() -> None:
    async with _local_lock:
        _local_revoked.clear()
