"""Redis connection construction keeps TLS identity verification enabled."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.core.cache import CacheClient
from app.core.config import settings


class CacheTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_url = settings.redis.url
        self.original_password = settings.redis.password
        CacheClient._instance = None

    async def asyncTearDown(self) -> None:
        settings.redis.url = self.original_url
        settings.redis.password = self.original_password
        CacheClient._instance = None

    async def test_rediss_connection_requires_certificate_and_hostname_checks(self) -> None:
        settings.redis.url = "rediss://redis.internal/0"
        settings.redis.password = "private"
        sentinel = object()
        with patch("app.core.cache.redis.from_url", return_value=sentinel) as from_url:
            self.assertIs(sentinel, await CacheClient._create_client())

        _, kwargs = from_url.call_args
        self.assertEqual("required", kwargs["ssl_cert_reqs"])
        self.assertIs(True, kwargs["ssl_check_hostname"])

    async def test_local_plain_redis_connection_does_not_receive_ssl_options(self) -> None:
        settings.redis.url = "redis://127.0.0.1:6379/0"
        sentinel = object()
        with patch("app.core.cache.redis.from_url", return_value=sentinel) as from_url:
            self.assertIs(sentinel, await CacheClient._create_client())

        _, kwargs = from_url.call_args
        self.assertNotIn("ssl_cert_reqs", kwargs)
        self.assertNotIn("ssl_check_hostname", kwargs)


if __name__ == "__main__":
    unittest.main()
