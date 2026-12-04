"""
Redis cache abstraction layer.
"""
from __future__ import annotations

import json
from typing import Any, Optional
from urllib.parse import urlsplit

import redis.asyncio as redis
from redis.asyncio import Redis

from app.core.config import settings


class CacheClient:
    """Redis cache client wrapper."""

    _instance: Optional[Redis] = None

    @classmethod
    async def get_client(cls) -> Redis:
        """Get or create Redis client."""
        if cls._instance is None:
            cls._instance = await cls._create_client()
        return cls._instance

    @classmethod
    async def _create_client(cls) -> Redis:
        """Create Redis connection pool."""
        connection_options: dict[str, Any] = {}
        if urlsplit(settings.redis.url.strip()).scheme.lower() == "rediss":
            # redis-py defaults to certificate verification but not hostname
            # verification.  Make both requirements explicit.  Non-local
            # startup validation rejects URL query options that could override
            # either value.
            connection_options.update(
                ssl_cert_reqs="required",
                ssl_check_hostname=True,
            )
        return redis.from_url(
            settings.redis.url,
            password=settings.redis.password,
            decode_responses=True,
            max_connections=20,
            **connection_options,
        )

    @classmethod
    async def close(cls) -> None:
        """Close Redis connection."""
        if cls._instance:
            close = getattr(cls._instance, "aclose", None) or cls._instance.close
            await close()
            cls._instance = None

    @classmethod
    def is_configured(cls, *, explicit_only: bool = False) -> bool:
        """Return whether Redis has a usable URL, optionally requiring explicit config."""
        if not settings.redis.url.strip():
            return False
        if not explicit_only:
            return True
        return "url" in settings.redis.model_fields_set

    @classmethod
    async def ping(cls) -> bool:
        """Verify that Redis accepts commands."""
        client = await cls.get_client()
        return bool(await client.ping())

    @classmethod
    async def get(cls, key: str) -> Optional[str]:
        """Get string value by key."""
        client = await cls.get_client()
        return await client.get(key)

    @classmethod
    async def set(
        cls,
        key: str,
        value: str,
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        """Set string value with optional TTL."""
        client = await cls.get_client()
        if ttl_seconds:
            return await client.setex(key, ttl_seconds, value)
        return await client.set(key, value)

    @classmethod
    async def delete(cls, key: str) -> int:
        """Delete key."""
        client = await cls.get_client()
        return await client.delete(key)

    @classmethod
    async def exists(cls, key: str) -> bool:
        """Check if key exists."""
        client = await cls.get_client()
        return await client.exists(key) > 0

    @classmethod
    async def expire(cls, key: str, ttl_seconds: int) -> bool:
        """Set expiration on existing key."""
        client = await cls.get_client()
        return await client.expire(key, ttl_seconds)

    @classmethod
    async def get_json(cls, key: str) -> Optional[Any]:
        """Get and parse JSON value."""
        value = await cls.get(key)
        if value is None:
            return None
        return json.loads(value)

    @classmethod
    async def set_json(
        cls,
        key: str,
        value: Any,
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        """Set JSON value (serialized)."""
        serialized = json.dumps(value, default=str)
        return await cls.set(key, serialized, ttl_seconds)

    @classmethod
    async def incr(cls, key: str) -> int:
        """Increment integer value."""
        client = await cls.get_client()
        return await client.incr(key)

    @classmethod
    async def sadd(cls, key: str, *members: str) -> int:
        """Add members to set."""
        client = await cls.get_client()
        return await client.sadd(key, *members)

    @classmethod
    async def srem(cls, key: str, *members: str) -> int:
        """Remove members from set."""
        client = await cls.get_client()
        return await client.srem(key, *members)

    @classmethod
    async def smembers(cls, key: str) -> set[str]:
        """Get all set members."""
        client = await cls.get_client()
        return await client.smembers(key)

    @classmethod
    async def hset(cls, key: str, mapping: dict[str, str]) -> int:
        """Set hash fields."""
        client = await cls.get_client()
        return await client.hset(key, mapping=mapping)

    @classmethod
    async def hgetall(cls, key: str) -> dict[str, str]:
        """Get all hash fields."""
        client = await cls.get_client()
        return await client.hgetall(key)

    @classmethod
    async def publish(cls, channel: str, message: str) -> int:
        """Publish message to channel."""
        client = await cls.get_client()
        return await client.publish(channel, message)
