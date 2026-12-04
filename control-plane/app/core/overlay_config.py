"""Configuration for the optional Headscale overlay control integration.

This module is intentionally independent from ``app.core.config`` so the
overlay provider can be introduced without changing the control-plane's
central settings object.
"""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[2]
ENV_FILES = () if os.environ.get("VPSAGG_DISABLE_ENV_FILES", "").strip().lower() in {
    "1", "true", "yes", "on"
} else (REPO_ROOT / ".env", CONTROL_PLANE_ROOT / ".env", ".env")


class OverlaySettings(BaseSettings):
    """Environment-backed settings for a private overlay provider."""

    model_config = SettingsConfigDict(
        env_prefix="CP_OVERLAY_",
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    provider: Literal["disabled", "headscale"] = "disabled"
    headscale_url: str = ""
    headscale_login_url: str = ""
    headscale_api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    headscale_ca_file: str = ""
    timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    verify_tls: bool = True
    enrollment_user_id: int = Field(default=0, ge=0, le=(2**64) - 1)
    enrollment_expiration_seconds: int = Field(default=900, ge=300, le=15 * 60)
    policy_mode: Literal["file", "database"] = "file"

    @field_validator("headscale_url", "headscale_login_url")
    @classmethod
    def validate_headscale_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return value

        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("headscale_url must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("headscale_url must not contain credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("headscale_url must not contain a query or fragment")
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("headscale_url contains an invalid port") from exc

        # Keep an optional reverse-proxy path prefix, but normalize the base so
        # relative API paths cannot accidentally discard it.
        normalized_path = parsed.path.rstrip("/")
        if any(part == ".." for part in normalized_path.split("/")):
            raise ValueError("headscale_url path must not contain parent traversal")
        return urlunsplit(
            (parsed.scheme.lower(), parsed.netloc, normalized_path, "", "")
        )

    @field_validator("headscale_ca_file")
    @classmethod
    def validate_headscale_ca_file(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return value
        path = Path(value)
        if not path.is_absolute() or "\x00" in value:
            raise ValueError("headscale_ca_file must be an absolute path")
        return str(path)

    @field_validator("headscale_login_url")
    @classmethod
    def require_secure_login_url(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        is_loopback = host == "localhost"
        try:
            is_loopback = is_loopback or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if parsed.scheme != "https" and not is_loopback:
            raise ValueError("headscale_login_url must use HTTPS except on loopback")
        return value

    @model_validator(mode="after")
    def require_secure_management_transport(self) -> "OverlaySettings":
        if self.headscale_ca_file and not self.verify_tls:
            raise ValueError("headscale_ca_file requires TLS verification")
        if not self.headscale_url:
            return self
        parsed = urlsplit(self.headscale_url)
        host = (parsed.hostname or "").lower()
        is_loopback = host == "localhost"
        try:
            is_loopback = is_loopback or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if not is_loopback and parsed.scheme != "https":
            raise ValueError("headscale_url must use HTTPS except on loopback")
        if not is_loopback and not self.verify_tls:
            raise ValueError("Headscale management TLS verification cannot be disabled")
        return self


overlay_settings = OverlaySettings()
