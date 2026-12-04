"""Shared administrator login limiter contracts."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.core.admin_login_rate_limit import AdminLoginRateLimiter
from app.core.cache import CacheClient
from app.core.config import settings


class _FakeRedis:
    def __init__(self) -> None:
        self.now = 0
        self.values: dict[str, int] = {}
        self.expires: dict[str, int] = {}

    def advance(self, seconds: int) -> None:
        self.now += seconds

    def _purge(self, key: str) -> None:
        if self.expires.get(key, self.now + 1) <= self.now:
            self.values.pop(key, None)
            self.expires.pop(key, None)

    async def get(self, key: str):
        self._purge(key)
        value = self.values.get(key)
        return None if value is None else str(value)

    async def eval(self, _script: str, _keys: int, key: str, _limit: int, ttl: int):
        self._purge(key)
        self.values[key] = self.values.get(key, 0) + 1
        self.expires.setdefault(key, self.now + int(ttl))
        return [self.values[key], self.expires[key] - self.now]

    async def delete(self, key: str) -> int:
        existed = int(key in self.values)
        self.values.pop(key, None)
        self.expires.pop(key, None)
        return existed


class AdminLoginRateLimiterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_limit = settings.api.login_failure_limit
        self.original_window = settings.api.login_failure_window_seconds
        settings.api.login_failure_limit = 3
        settings.api.login_failure_window_seconds = 60

    async def asyncTearDown(self) -> None:
        settings.api.login_failure_limit = self.original_limit
        settings.api.login_failure_window_seconds = self.original_window

    async def test_replicas_share_atomic_budget_and_ttl(self) -> None:
        redis = _FakeRedis()
        first = AdminLoginRateLimiter()
        second = AdminLoginRateLimiter()
        with (
            patch.object(AdminLoginRateLimiter, "_redis_enabled", return_value=True),
            patch.object(CacheClient, "get_client", AsyncMock(return_value=redis)),
        ):
            await first.fail("account:owner")
            await second.fail("account:owner")
            self.assertFalse(await first.blocked("account:owner"))
            await first.fail("account:owner")
            self.assertTrue(await second.blocked("account:owner"))

            redis.advance(60)
            self.assertFalse(await second.blocked("account:owner"))

            await first.fail("account:owner")
            await second.clear("account:owner")
            self.assertFalse(await first.blocked("account:owner"))

    async def test_unavailable_shared_store_fails_closed(self) -> None:
        limiter = AdminLoginRateLimiter()
        with (
            patch.object(AdminLoginRateLimiter, "_redis_enabled", return_value=True),
            patch.object(
                CacheClient,
                "get_client",
                AsyncMock(side_effect=ConnectionError("redis unavailable")),
            ),
        ):
            self.assertTrue(await limiter.blocked("source:203.0.113.10"))


if __name__ == "__main__":
    unittest.main()
