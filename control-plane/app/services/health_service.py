"""Liveness-adjacent dependency checks for control-plane readiness."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.cache import CacheClient
from app.core.config import ENV_FILES
from app.core.db import check_db_connection
from app.core.overlay_config import overlay_settings
from app.services.overlay_control_health import (
    OverlayControlHealthCache,
    overlay_control_health_cache,
)

AsyncProbe = Callable[[], Awaitable[Any]]
WorkerStatusProvider = Callable[[], dict[str, Any]]


class ReadinessSettings(BaseSettings):
    """Readiness policy kept separate from application feature settings."""

    timeout_seconds: float = 2.0
    redis_required: bool = False
    overlay_snapshot_max_age_seconds: float = Field(default=45.0, gt=0.0, le=300.0)

    model_config = SettingsConfigDict(
        env_prefix="CP_HEALTH_",
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )


readiness_settings = ReadinessSettings()


class HealthService:
    """Check required dependencies without turning liveness into a deep probe."""

    def __init__(
        self,
        *,
        database_probe: AsyncProbe = check_db_connection,
        redis_probe: AsyncProbe = CacheClient.ping,
        timeout_seconds: Optional[float] = None,
        redis_required: Optional[bool] = None,
        redis_configured: Optional[bool] = None,
        worker_status_provider: Optional[WorkerStatusProvider] = None,
        overlay_probe: AsyncProbe | None = None,
        overlay_required: bool | None = None,
        overlay_health_cache: OverlayControlHealthCache | None = None,
        overlay_snapshot_max_age_seconds: float | None = None,
    ) -> None:
        self.database_probe = database_probe
        self.redis_probe = redis_probe
        self.timeout_seconds = timeout_seconds or readiness_settings.timeout_seconds
        self.redis_required = (
            readiness_settings.redis_required
            if redis_required is None
            else redis_required
        )
        self.redis_configured = (
            CacheClient.is_configured(explicit_only=True)
            if redis_configured is None
            else redis_configured
        )
        self.worker_status_provider = worker_status_provider
        self.overlay_required = (
            overlay_settings.provider != "disabled"
            if overlay_required is None
            else overlay_required
        )
        self.overlay_health_cache = (
            overlay_control_health_cache
            if overlay_health_cache is None
            else overlay_health_cache
        )
        self.overlay_snapshot_max_age_seconds = (
            readiness_settings.overlay_snapshot_max_age_seconds
            if overlay_snapshot_max_age_seconds is None
            else overlay_snapshot_max_age_seconds
        )
        if self.overlay_snapshot_max_age_seconds <= 0:
            raise ValueError("overlay snapshot max age must be positive")
        self.overlay_probe = overlay_probe or self._cached_overlay_control_probe

    async def readiness(self) -> tuple[bool, dict[str, Any]]:
        """Return readiness and a JSON-safe component report."""
        database = await self._check("database", self.database_probe, required=True)
        checks = {"database": database}

        if self.overlay_required:
            checks["overlay_control"] = await self._check(
                "overlay_control",
                self.overlay_probe,
                required=True,
            )

        if self.redis_configured or self.redis_required:
            if self.redis_configured:
                checks["redis"] = await self._check(
                    "redis",
                    self.redis_probe,
                    required=self.redis_required,
                )
            else:
                checks["redis"] = {
                    "status": "down",
                    "required": True,
                    "error": "not_configured",
                }

        ready = all(
            check["status"] == "up"
            for check in checks.values()
            if check["required"]
        )
        report: dict[str, Any] = {
            "status": "ready" if ready else "not_ready",
            "checks": checks,
        }
        if self.worker_status_provider is not None:
            report["workers"] = self.worker_status_provider()
        return ready, report

    async def _cached_overlay_control_probe(self) -> bool:
        snapshot = self.overlay_health_cache.get(
            max_age_seconds=self.overlay_snapshot_max_age_seconds,
        )
        return snapshot is not None and snapshot.healthy

    async def _check(self, name: str, probe: AsyncProbe, *, required: bool) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(probe(), timeout=self.timeout_seconds)
            if result is False:
                raise RuntimeError(f"{name} probe returned false")
        except asyncio.TimeoutError:
            return {
                "status": "down",
                "required": required,
                "error": "timeout",
                "latency_ms": self._elapsed_ms(started),
            }
        except Exception as exc:
            return {
                "status": "down",
                "required": required,
                "error": type(exc).__name__,
                "latency_ms": self._elapsed_ms(started),
            }
        return {
            "status": "up",
            "required": required,
            "latency_ms": self._elapsed_ms(started),
        }

    @staticmethod
    def _elapsed_ms(started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 2)
