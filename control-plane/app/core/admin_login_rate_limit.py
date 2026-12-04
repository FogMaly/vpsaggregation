"""Redis-backed atomic administrator login rate limiter with bounded local fallback."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict, deque

from app.core.cache import CacheClient
from app.core.config import LOCAL_ENVIRONMENTS, settings

logger = logging.getLogger(__name__)

MAX_LOCAL_TRACKED_KEYS = 4096
REDIS_KEY_PREFIX = "vpsagg:auth:rl:"

_ATOMIC_INCR_EXPIRE_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
    ttl = tonumber(ARGV[2])
end
return {current, ttl}
"""


def _normalize_bucket_key(raw_key: str) -> str:
    digest = hashlib.sha256(raw_key.encode("utf-8", errors="replace")).hexdigest()
    return f"{REDIS_KEY_PREFIX}{digest}"


class AdminLoginRateLimiter:
    """Shared Redis rate limiter (fail-closed in non-local envs) with bounded in-memory fallback."""

    def __init__(self, *, max_local_keys: int = MAX_LOCAL_TRACKED_KEYS) -> None:
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = asyncio.Lock()
        self._max_local_keys = max(64, max_local_keys)

    @classmethod
    def _redis_enabled(cls) -> bool:
        env = settings.environment.strip().lower()
        return env not in LOCAL_ENVIRONMENTS and CacheClient.is_configured()

    @staticmethod
    def _default_limit(limit: int | None) -> int:
        return max(limit if limit is not None else settings.api.login_failure_limit, 1)

    @staticmethod
    def _default_window(window_seconds: int | None) -> int:
        return max(
            window_seconds if window_seconds is not None else settings.api.login_failure_window_seconds,
            1,
        )

    def _evict_local_locked(self, now: float, window: int) -> None:
        cutoff = now - window
        expired_keys: list[str] = []
        for k, values in self._failures.items():
            while values and values[0] <= cutoff:
                values.popleft()
            if not values:
                expired_keys.append(k)
        for k in expired_keys:
            self._failures.pop(k, None)
        while len(self._failures) >= self._max_local_keys:
            self._failures.popitem(last=False)

    async def blocked(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_seconds: int | None = None,
    ) -> bool:
        effective_limit = self._default_limit(limit)
        effective_window = self._default_window(window_seconds)
        if self._redis_enabled():
            redis_key = _normalize_bucket_key(key)
            try:
                client = await CacheClient.get_client()
                raw = await client.get(redis_key)
                if raw is None:
                    return False
                return int(raw) >= effective_limit
            except Exception:
                logger.warning(
                    "Admin login rate limiter Redis check failed; failing closed",
                    exc_info=True,
                )
                return True

        now = time.monotonic()
        cutoff = now - effective_window
        async with self._lock:
            values = self._failures.get(key)
            if not values:
                return False
            while values and values[0] <= cutoff:
                values.popleft()
            if not values:
                self._failures.pop(key, None)
                return False
            return len(values) >= effective_limit

    async def retry_after(
        self,
        key: str,
        *,
        window_seconds: int | None = None,
    ) -> int:
        effective_window = self._default_window(window_seconds)
        if self._redis_enabled():
            redis_key = _normalize_bucket_key(key)
            try:
                client = await CacheClient.get_client()
                ttl_fn = getattr(client, "ttl", None)
                if callable(ttl_fn):
                    ttl = await ttl_fn(redis_key)
                    if isinstance(ttl, int) and ttl > 0:
                        return ttl
                return effective_window
            except Exception:
                return effective_window

        now = time.monotonic()
        cutoff = now - effective_window
        async with self._lock:
            values = self._failures.get(key)
            if not values:
                return effective_window
            while values and values[0] <= cutoff:
                values.popleft()
            if not values:
                self._failures.pop(key, None)
                return effective_window
            remaining = int((values[0] + effective_window) - now) + 1
            return max(1, min(remaining, effective_window))

    async def fail(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_seconds: int | None = None,
    ) -> int:
        effective_limit = self._default_limit(limit)
        effective_window = self._default_window(window_seconds)
        if self._redis_enabled():
            redis_key = _normalize_bucket_key(key)
            try:
                client = await CacheClient.get_client()
                result = await client.eval(
                    _ATOMIC_INCR_EXPIRE_LUA,
                    1,
                    redis_key,
                    effective_limit,
                    effective_window,
                )
                if isinstance(result, (list, tuple)) and result:
                    return int(result[0])
                return 1
            except Exception:
                logger.warning(
                    "Admin login rate limiter Redis increment failed",
                    exc_info=True,
                )
                return effective_limit

        now = time.monotonic()
        async with self._lock:
            self._evict_local_locked(now, effective_window)
            values = self._failures.get(key)
            if values is None:
                values = deque()
                self._failures[key] = values
            else:
                self._failures.move_to_end(key)
            values.append(now)
            return len(values)

    async def clear(self, key: str) -> None:
        if self._redis_enabled():
            redis_key = _normalize_bucket_key(key)
            try:
                client = await CacheClient.get_client()
                await client.delete(redis_key)
            except Exception:
                logger.warning(
                    "Admin login rate limiter Redis clear failed",
                    exc_info=True,
                )
            return

        async with self._lock:
            self._failures.pop(key, None)

    async def blocked_any(
        self,
        buckets: list[tuple[str, int, int]],
    ) -> tuple[bool, int]:
        """Return (is_blocked, retry_after_seconds) across multiple (key, limit, window) buckets."""
        max_retry = 0
        any_blocked = False
        for key, limit, window in buckets:
            if await self.blocked(key, limit=limit, window_seconds=window):
                any_blocked = True
                max_retry = max(max_retry, await self.retry_after(key, window_seconds=window))
        return any_blocked, max_retry

    async def fail_all(self, buckets: list[tuple[str, int, int]]) -> None:
        for key, limit, window in buckets:
            await self.fail(key, limit=limit, window_seconds=window)

    async def clear_all(self, keys: list[str]) -> None:
        for key in keys:
            await self.clear(key)
