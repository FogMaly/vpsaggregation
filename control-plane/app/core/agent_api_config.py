"""Configuration for the external, scoped Agent API."""
from __future__ import annotations

import re

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ENV_FILES


class AgentAPISettings(BaseSettings):
    """Environment-backed kill switch and credentials for the scoped Agent API."""

    model_config = SettingsConfigDict(
        env_prefix="CP_AGENT_API_",
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = False
    # `clients` is the production credential registry. It contains JSON
    # metadata plus SHA-256 digests of high-entropy API keys, never raw keys.
    clients: SecretStr = Field(default_factory=lambda: SecretStr(""))
    # Comma-separated raw keys remain a local/backward-compatibility bridge.
    keys: SecretStr = Field(default_factory=lambda: SecretStr(""))
    key_header: str = "X-Agent-API-Key"
    audience: str = "vpsaggregation-agent-v1"
    requests_per_minute: int = Field(default=120, ge=1, le=10_000)
    intents_per_hour: int = Field(default=30, ge=1, le=10_000)

    @field_validator("key_header")
    @classmethod
    def validate_header_name(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+", value):
            raise ValueError("key_header must be a valid HTTP header name")
        return value

    @field_validator("audience")
    @classmethod
    def validate_audience(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{2,127}", value):
            raise ValueError("audience must be a bounded identifier")
        return value


agent_api_settings = AgentAPISettings()
