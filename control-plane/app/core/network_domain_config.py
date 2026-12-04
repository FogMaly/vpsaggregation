"""Non-secret deployment boundaries for public-domain automation."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[2]
ENV_FILES = () if os.environ.get("VPSAGG_DISABLE_ENV_FILES", "").strip().lower() in {
    "1", "true", "yes", "on"
} else (REPO_ROOT / ".env", CONTROL_PLANE_ROOT / ".env", ".env")


class NetworkDomainAutomationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CP_NETWORK_DOMAIN_",
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    automation_enabled: bool = False
    expected_target_ips: list[str] = Field(default_factory=list)
    preflight_timeout_seconds: float = Field(default=4.0, gt=0.0, le=15.0)

    @field_validator("expected_target_ips", mode="before")
    @classmethod
    def split_target_ips(cls, value):
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("expected_target_ips")
    @classmethod
    def validate_target_ips(cls, values: list[str]) -> list[str]:
        normalized = []
        for value in values:
            address = ipaddress.ip_address(value)
            if not address.is_global:
                raise ValueError("expected target IPs must be public addresses")
            normalized.append(str(address))
        return sorted(set(normalized))


network_domain_settings = NetworkDomainAutomationSettings()
