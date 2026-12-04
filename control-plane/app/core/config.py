"""
Core configuration for the control plane.
Loads from environment variables with sensible defaults.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[2]
ENV_FILES = () if os.environ.get("VPSAGG_DISABLE_ENV_FILES", "").strip().lower() in {
    "1", "true", "yes", "on"
} else (
    REPO_ROOT / ".env",
    CONTROL_PLANE_ROOT / ".env",
    ".env",
)


class _EnvSettings(BaseSettings):
    """Shared environment-file behavior for all control-plane settings."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )


class DatabaseSettings(_EnvSettings):
    url: str = Field(
        default="postgresql+asyncpg://postgres:change-me-in-env@127.0.0.1:5432/control_plane"
    )
    pool_size: int = 10
    max_overflow: int = 20
    auto_create_schema: Optional[bool] = None

    model_config = SettingsConfigDict(env_prefix="CP_DB_")


class RedisSettings(_EnvSettings):
    url: str = Field(default="redis://localhost:6379/0")
    password: Optional[str] = None

    model_config = SettingsConfigDict(env_prefix="CP_REDIS_")


class APISettings(_EnvSettings):
    host: str = "0.0.0.0"
    port: int = 34011
    reload: bool = False
    workers: int = 1
    process_role: str = Field(default="all", pattern=r"^(api|worker|all)$")
    proxy_headers: bool = True
    forwarded_allow_ips: str = "127.0.0.1"
    root_path: str = ""
    secret_key: str = Field(default="")
    session_hours: int = Field(default=24, ge=1, le=720)
    api_key_header: str = "X-API-Key"
    node_token_header: str = "X-Node-Token"
    api_keys: str = ""
    node_api_keys: str = ""
    cors_origins: list[str] = ["*"]
    login_failure_limit: int = 10
    login_failure_window_seconds: int = 300
    password_argon2_time_cost: int = Field(default=2, ge=1, le=10)
    password_argon2_memory_kib: int = Field(default=65_536, ge=8_192, le=262_144)
    password_argon2_parallelism: int = Field(default=1, ge=1, le=8)
    password_hash_concurrency: int = Field(default=2, ge=1, le=16)

    model_config = SettingsConfigDict(env_prefix="CP_API_")


class HeartbeatSettings(_EnvSettings):
    interval_seconds: int = 15
    timeout_seconds: int = 150
    degraded_threshold_rtt_ms: float = 150.0
    degraded_threshold_packet_loss: float = 5.0
    degraded_threshold_cpu: float = 85.0
    degraded_threshold_mem: float = 90.0

    model_config = SettingsConfigDict(env_prefix="CP_HB_")


class DataPlaneSettings(_EnvSettings):
    """Independent provider/consumer process liveness controls."""

    heartbeat_interval_seconds: int = Field(default=15, ge=5, le=60)
    worker_interval_seconds: int = Field(default=15, ge=5, le=60)
    stale_after_seconds: int = Field(default=75, ge=60, le=90)
    observed_clock_skew_seconds: int = Field(default=300, ge=30, le=3600)
    worker_batch_size: int = Field(default=500, ge=1, le=500)
    legacy_compat_until: Optional[datetime] = None
    legacy_compat_node_ids: str = ""
    direct_https_enabled: bool = False
    reverse_relay_origin: str = ""

    model_config = SettingsConfigDict(env_prefix="CP_DATA_PLANE_")


class PathSelectorSettings(_EnvSettings):
    decision_ttl_seconds: int = 60
    min_switch_interval_seconds: int = 60
    no_candidate_retry_seconds: int = 10

    weight_health_score: float = 0.40
    weight_free_bandwidth: float = 0.25
    weight_latency: float = 0.20
    weight_role_preference: float = 0.10
    weight_manual_priority: float = 0.05

    model_config = SettingsConfigDict(env_prefix="CP_SELECTOR_")


class IngressPublisherSettings(_EnvSettings):
    default_ttl_seconds: int = 120
    min_switch_interval_seconds: int = 60
    observation_cycles_before_switch: int = 3

    model_config = SettingsConfigDict(env_prefix="CP_INGRESS_")


class TransferSettings(_EnvSettings):
    plan_ttl_seconds: int = 300
    token_ttl_seconds: int = Field(default=60, ge=15, le=60)
    provider_port: int = 18080
    direct_max_bytes: int = 8 * 1024 * 1024
    multi_source_min_bytes: int = 16 * 1024 * 1024
    min_chunk_bytes: int = 4 * 1024 * 1024
    max_chunk_bytes: int = 32 * 1024 * 1024
    target_chunk_count: int = 32
    # 0 = unlimited: schedule across all eligible providers that pass node/tier/pool gates.
    max_providers: int = Field(default=0, ge=0)
    max_parallelism: int = Field(default=0, ge=0)
    rate_policy_enabled: bool = True
    https_cold_start_parallelism: int = Field(default=4, ge=1, le=4)
    # 0 = unlimited; default 16 keeps 10-node HTTPS plans from opening 40
    # mutually-congesting streams across a single international uplink.
    max_aggregate_https_streams: int = Field(default=16, ge=0, le=256)
    link_history_days: int = Field(default=30, ge=1, le=365)
    link_history_report_limit: int = Field(default=500, ge=10, le=5000)
    link_observation_max_age_seconds: int = Field(default=900, ge=30, le=86400)
    link_bandwidth_headroom_ratio: float = Field(default=0.85, gt=0, le=1)
    link_failure_rate_threshold: float = Field(default=0.25, ge=0, lt=1)
    link_min_parallel_samples: int = Field(default=2, ge=1, le=20)
    link_transport_half_open_seconds: int = Field(default=900, ge=60, le=86400)
    primary_provider_ids: str = ""
    fallback_provider_ids: str = ""
    provider_ca_file: str = ""
    provider_ca_key_file: str = ""
    provider_cert_validity_days: int = Field(default=365, ge=7, le=825)
    desktop_upload_dir: str = ""
    desktop_upload_public_base_url: str = ""
    desktop_upload_relay_node_id: str = "fs-cp-upload-relay"
    desktop_upload_chunk_bytes: int = Field(default=8 * 1024 * 1024, ge=256 * 1024, le=64 * 1024 * 1024)
    desktop_upload_max_bytes: int = Field(default=20 * 1024**3, ge=1024 * 1024)
    desktop_upload_max_total_bytes: int = Field(default=20 * 1024**3, ge=1024 * 1024)
    desktop_upload_min_free_bytes: int = Field(default=15 * 1024**3, ge=0)
    desktop_upload_ttl_seconds: int = Field(default=24 * 3600, ge=300, le=7 * 24 * 3600)
    desktop_upload_multi_node_enabled: bool = True
    desktop_upload_multi_node_count: int = Field(default=3, ge=2, le=8)
    desktop_upload_multi_node_min_bytes: int = Field(default=1 * 1024 * 1024, ge=1)
    desktop_upload_provider_tls_port: int = Field(default=18444, ge=1, le=65535)
    desktop_upload_allow_cn_providers: bool = False
    desktop_upload_allow_user_device_providers: bool = False
    require_configured_primary: bool = False
    lease_seconds: int = 60
    chunk_max_attempts: int = 3
    plan_max_attempts: int = 3
    provider_cooldown_base_seconds: int = 300
    provider_cooldown_max_seconds: int = 3600
    provider_cooldown_exponent_cap: int = 4
    provider_reputation_initial_score: float = 1.0
    provider_reputation_success_boost: float = 0.05
    provider_reputation_failure_penalty: float = 0.20
    provider_global_reputation_weight: float = 0.50
    provider_reputation_recovery_window_seconds: int = 86400

    weight_health_score: float = 0.35
    weight_free_bandwidth: float = 0.25
    weight_latency: float = 0.20
    weight_load: float = 0.10
    weight_reputation: float = 0.05
    weight_manual_priority: float = 0.05

    model_config = SettingsConfigDict(env_prefix="CP_TRANSFER_")


class StorageBackendSettings(_EnvSettings):
    backend: str = "internal"
    endpoint_url: str = ""
    public_endpoint_url: str = ""
    region: str = "us-east-1"
    bucket: str = "vpsagg-storage"
    device_id: str = ""
    device_label: str = ""
    access_key: str = ""
    secret_key: str = ""
    force_path_style: bool = True
    min_replicas: int = 2
    preferred_backends: str = "garage,seaweedfs,minio"
    credential_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    connector_timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    # Read-only NAS tree (volume -> account -> files) served by the WebDAV
    # connector at /<volume>/...; empty connector id picks the first enabled
    # WebDAV connector.
    browse_volumes: str = "volume1,volume2,volume3"
    browse_connector_id: str = ""
    browse_default_account: str = ""

    model_config = SettingsConfigDict(env_prefix="CP_STORAGE_")


class RemoteExecSettings(_EnvSettings):
    enabled: bool = False

    model_config = SettingsConfigDict(env_prefix="CP_REMOTE_EXEC_")


class NodeCredentialSettings(_EnvSettings):
    """Keyed-at-rest node credentials."""

    hmac_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    active_version: int = Field(default=1, ge=1, le=1_000_000)

    model_config = SettingsConfigDict(env_prefix="CP_NODE_CREDENTIAL_")


class CleanupSettings(_EnvSettings):
    heartbeat_retention_days: int = 7
    decision_retention_days: int = 30
    event_retention_days: int = 90

    model_config = SettingsConfigDict(env_prefix="CP_CLEANUP_")


class Settings(_EnvSettings):
    app_name: str = "VPS Aggregation Control Plane"
    version: str = "0.2.0"
    debug: bool = False
    environment: str = Field(
        default="production",
        validation_alias=AliasChoices("CP_ENVIRONMENT", "ENVIRONMENT", "environment"),
    )

    project_root: Path = CONTROL_PLANE_ROOT

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    api: APISettings = Field(default_factory=APISettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    data_plane: DataPlaneSettings = Field(default_factory=DataPlaneSettings)
    selector: PathSelectorSettings = Field(default_factory=PathSelectorSettings)
    ingress: IngressPublisherSettings = Field(default_factory=IngressPublisherSettings)
    transfer: TransferSettings = Field(default_factory=TransferSettings)
    storage: StorageBackendSettings = Field(default_factory=StorageBackendSettings)
    remote_exec: RemoteExecSettings = Field(default_factory=RemoteExecSettings)
    node_credential: NodeCredentialSettings = Field(default_factory=NodeCredentialSettings)
    cleanup: CleanupSettings = Field(default_factory=CleanupSettings)


settings = Settings()

LOCAL_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "testing"})
PLACEHOLDER_MARKERS = ("change-me", "changeme", "replace-me", "example-secret")


def validate_runtime_security(
    config: Settings | None = None,
    agent_config: Any | None = None,
) -> None:
    """Minimal startup sanity check (enterprise audit/OIDC/keyring shell stripped)."""
    config = config or settings
    if config.environment.strip().lower() in LOCAL_ENVIRONMENTS:
        return
    secret_key = config.api.secret_key.strip()
    if len(secret_key.encode("utf-8")) < 16 or any(
        marker in secret_key.lower() for marker in PLACEHOLDER_MARKERS
    ):
        raise RuntimeError(
            "CP_API_SECRET_KEY must be set to a non-placeholder value (at least 16 bytes) in non-local environments"
        )
