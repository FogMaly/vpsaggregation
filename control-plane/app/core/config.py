"""
Core configuration for the control plane.
Loads from environment variables with sensible defaults.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings


class DatabaseSettings(BaseSettings):
    url: str = Field(default="postgresql+asyncpg://postgres:postgres@localhost:5432/control_plane")
    pool_size: int = 10
    max_overflow: int = 20

    class Config:
        env_prefix = "CP_DB_"


class RedisSettings(BaseSettings):
    url: str = Field(default="redis://localhost:6379/0")
    password: Optional[str] = Field(default=None, env="CP_REDIS_PASSWORD")

    class Config:
        env_prefix = "CP_REDIS_"


class APISettings(BaseSettings):
    host: str = "0.0.0.0"
    port: int = 8000
    reload: bool = False
    workers: int = 1
    secret_key: str = Field(default="change-me-in-production")
    api_key_header: str = "X-API-Key"
    cors_origins: list[str] = ["*"]

    class Config:
        env_prefix = "CP_API_"


class HeartbeatSettings(BaseSettings):
    interval_seconds: int = 15
    timeout_seconds: int = 45
    degraded_threshold_rtt_ms: float = 150.0
    degraded_threshold_packet_loss: float = 5.0
    degraded_threshold_cpu: float = 85.0
    degraded_threshold_mem: float = 90.0

    class Config:
        env_prefix = "CP_HB_"


class PathSelectorSettings(BaseSettings):
    decision_ttl_seconds: int = 60
    min_switch_interval_seconds: int = 60
    no_candidate_retry_seconds: int = 10

    # Scoring weights
    weight_health_score: float = 0.40
    weight_free_bandwidth: float = 0.25
    weight_latency: float = 0.20
    weight_role_preference: float = 0.10
    weight_manual_priority: float = 0.05

    class Config:
        env_prefix = "CP_SELECTOR_"


class IngressPublisherSettings(BaseSettings):
    default_ttl_seconds: int = 120
    min_switch_interval_seconds: int = 60
    observation_cycles_before_switch: int = 3

    class Config:
        env_prefix = "CP_INGRESS_"


class CleanupSettings(BaseSettings):
    heartbeat_retention_days: int = 7
    decision_retention_days: int = 30
    event_retention_days: int = 90

    class Config:
        env_prefix = "CP_CLEANUP_"


class Settings(BaseSettings):
    app_name: str = "VPS Aggregation Control Plane"
    version: str = "0.1.0"
    debug: bool = False
    environment: str = "development"

    project_root: Path = Path(__file__).parent.parent.parent

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    api: APISettings = Field(default_factory=APISettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    selector: PathSelectorSettings = Field(default_factory=PathSelectorSettings)
    ingress: IngressPublisherSettings = Field(default_factory=IngressPublisherSettings)
    cleanup: CleanupSettings = Field(default_factory=CleanupSettings)

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
