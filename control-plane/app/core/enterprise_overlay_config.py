"""Strict, explicit configuration for enterprise overlay API adapters."""
from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


_TAILNET_RE = re.compile(r"^(?:-|[A-Za-z0-9][A-Za-z0-9.@_-]{0,252})$")
_RESOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def _validate_secret(value: SecretStr, label: str) -> SecretStr:
    secret = value.get_secret_value()
    if not 16 <= len(secret) <= 4096:
        raise ValueError(f"{label} must contain 16 to 4096 characters")
    if any(character.isspace() or ord(character) < 0x20 for character in secret):
        raise ValueError(f"{label} must not contain whitespace or control characters")
    return value


def _secure_url(value: str, label: str, *, required_suffix: str | None = None) -> str:
    if value != value.strip() or any(
        ord(character) < 0x20 or ord(character) == 0x7F for character in value
    ):
        raise ValueError(f"{label} must not contain whitespace or control characters")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"{label} must be an absolute HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{label} must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{label} must not contain a query or fragment")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError(f"{label} contains an invalid port") from exc
    normalized_path = parsed.path.rstrip("/")
    if any(part in {".", ".."} for part in normalized_path.split("/")):
        raise ValueError(f"{label} path contains traversal")
    if required_suffix and not normalized_path.endswith(required_suffix):
        raise ValueError(f"{label} path must end with {required_suffix}")
    return urlunsplit(("https", parsed.netloc, normalized_path, "", ""))


class TailscaleEnterpriseSettings(BaseModel):
    """Tailscale SaaS API configuration using a scoped bearer access token."""

    model_config = ConfigDict(extra="forbid", strict=True)

    # Pin the credential destination. Tailscale's supported API is SaaS-hosted.
    api_url: Literal["https://api.tailscale.com/api/v2"] = (
        "https://api.tailscale.com/api/v2"
    )
    tailnet: str
    access_token: SecretStr
    login_url: Literal["https://login.tailscale.com"] = "https://login.tailscale.com"
    timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    verify_tls: Literal[True] = True
    enrollment_expiration_seconds: int = Field(
        default=900, ge=300, le=30 * 24 * 60 * 60
    )
    enrollment_tags: tuple[str, ...]

    @field_validator("tailnet")
    @classmethod
    def validate_tailnet(cls, value: str) -> str:
        if not _TAILNET_RE.fullmatch(value):
            raise ValueError("tailnet contains characters that are unsafe in an API path")
        return value

    @field_validator("access_token")
    @classmethod
    def validate_access_token(cls, value: SecretStr) -> SecretStr:
        return _validate_secret(value, "access_token")

    @field_validator("enrollment_tags")
    @classmethod
    def validate_enrollment_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or len(value) > 32 or len(set(value)) != len(value):
            raise ValueError("enrollment_tags must contain 1 to 32 unique tags")
        tag_re = re.compile(r"^tag:[A-Za-z][A-Za-z0-9-]{0,62}$")
        if any(not tag_re.fullmatch(tag) for tag in value):
            raise ValueError("enrollment_tags contains an invalid Tailscale tag")
        return value


class NetBirdSettings(BaseModel):
    """NetBird Cloud or self-hosted Management API configuration."""

    model_config = ConfigDict(extra="forbid", strict=True)

    api_url: str = "https://api.netbird.io/api"
    management_url: str = "https://api.netbird.io"
    access_token: SecretStr
    auth_scheme: Literal["token", "bearer"] = "token"
    timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    verify_tls: Literal[True] = True
    enrollment_expiration_seconds: int = Field(
        default=86400, ge=86400, le=365 * 24 * 60 * 60
    )
    enrollment_group_ids: tuple[str, ...] = ()
    enrollment_key_name: str = Field(default="vpsaggregation enrollment", min_length=1, max_length=64)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        return _secure_url(value, "api_url", required_suffix="/api")

    @field_validator("management_url")
    @classmethod
    def validate_management_url(cls, value: str) -> str:
        return _secure_url(value, "management_url")

    @field_validator("access_token")
    @classmethod
    def validate_access_token(cls, value: SecretStr) -> SecretStr:
        return _validate_secret(value, "access_token")

    @field_validator("enrollment_group_ids")
    @classmethod
    def validate_group_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > 64 or len(set(value)) != len(value):
            raise ValueError("enrollment_group_ids must contain at most 64 unique IDs")
        if any(not _RESOURCE_ID_RE.fullmatch(group_id) for group_id in value):
            raise ValueError("enrollment_group_ids contains an invalid resource ID")
        return value

    @model_validator(mode="after")
    def require_same_management_origin(self) -> "NetBirdSettings":
        api = urlsplit(self.api_url)
        management = urlsplit(self.management_url)
        if (api.hostname, api.port or 443) != (
            management.hostname,
            management.port or 443,
        ):
            raise ValueError("api_url and management_url must use the same origin")
        return self
