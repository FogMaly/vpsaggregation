"""Normalized NAS and object-storage connector models."""
from __future__ import annotations

import ipaddress
import re
from datetime import datetime
from enum import Enum
from typing import Any, Optional
from urllib.parse import unquote, urlsplit, urlunsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class StorageConnectorKind(str, Enum):
    WEBDAV = "webdav"
    S3 = "s3"
    HTTP = "http"


class StorageConnectorStatus(str, Enum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    DISABLED = "disabled"


class StorageConnectorORM(Base):
    __tablename__ = "storage_connectors"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('webdav', 's3', 'http')",
            name="ck_storage_connectors_kind",
        ),
        CheckConstraint(
            "status IN ('unknown', 'healthy', 'unhealthy', 'disabled')",
            name="ck_storage_connectors_status",
        ),
        CheckConstraint(
            "capacity_total_bytes IS NULL OR capacity_total_bytes >= 0",
            name="ck_storage_connectors_capacity_total",
        ),
        CheckConstraint(
            "capacity_available_bytes IS NULL OR capacity_available_bytes >= 0",
            name="ck_storage_connectors_capacity_available",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    connector_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    endpoint_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    bucket: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    base_path: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    region: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    node_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("nodes.node_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    verify_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    egress_allow_cidrs_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
    )
    egress_allow_hostnames_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=StorageConnectorStatus.UNKNOWN.value,
        index=True,
    )
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    capacity_total_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    capacity_available_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    credentials_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


def _strip_required(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("value must not be blank")
    return value


def _normalize_optional(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _normalize_endpoint_url(value: str) -> str:
    value = _strip_required(value)
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("endpoint_url must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("endpoint_url must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("endpoint_url must not contain a query or fragment")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("endpoint_url contains an invalid port") from exc
    normalized_path = parsed.path.rstrip("/")
    if any(unquote(part) in {".", ".."} for part in normalized_path.split("/")):
        raise ValueError("endpoint_url path must not contain parent traversal")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, normalized_path, "", ""))


def _normalize_base_path(value: Optional[str]) -> Optional[str]:
    value = _normalize_optional(value)
    if value is None:
        return None
    parts = [part for part in value.replace("\\", "/").split("/") if part]
    if any(unquote(part) in {".", ".."} for part in parts):
        raise ValueError("base_path must not contain relative traversal")
    return "/".join(parts) or None


MAX_EGRESS_ALLOWLIST_ENTRIES = 64
_HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_egress_cidrs(value: list[str]) -> list[str]:
    if len(value) > MAX_EGRESS_ALLOWLIST_ENTRIES:
        raise ValueError("egress_allow_cidrs has too many entries")

    networks: dict[str, ipaddress.IPv4Network | ipaddress.IPv6Network] = {}
    for item in value:
        normalized = _strip_required(item)
        if "%" in normalized:
            raise ValueError("egress_allow_cidrs contains an invalid CIDR")
        try:
            network = ipaddress.ip_network(normalized, strict=False)
        except ValueError:
            raise ValueError("egress_allow_cidrs contains an invalid CIDR") from None
        networks[str(network)] = network

    return [
        str(network)
        for network in sorted(
            networks.values(),
            key=lambda item: (item.version, int(item.network_address), item.prefixlen),
        )
    ]


def normalize_egress_hostname(value: str) -> str:
    hostname = _strip_required(value).rstrip(".").lower()
    if not hostname:
        raise ValueError("egress_allow_hostnames contains an invalid hostname")
    try:
        hostname = hostname.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("egress_allow_hostnames contains an invalid hostname") from None
    if len(hostname) > 253:
        raise ValueError("egress_allow_hostnames contains an invalid hostname")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ValueError("egress_allow_hostnames must contain hostnames, not IP addresses")
    if any(not _HOSTNAME_LABEL_RE.fullmatch(label) for label in hostname.split(".")):
        raise ValueError("egress_allow_hostnames contains an invalid hostname")
    return hostname


def normalize_egress_hostnames(value: list[str]) -> list[str]:
    if len(value) > MAX_EGRESS_ALLOWLIST_ENTRIES:
        raise ValueError("egress_allow_hostnames has too many entries")
    return sorted({normalize_egress_hostname(item) for item in value})


SENSITIVE_METADATA_MARKERS = (
    "access_key",
    "api_key",
    "authorization",
    "bearer",
    "credential",
    "password",
    "secret",
    "session_token",
    "token",
)


def _validate_public_metadata(value: dict[str, Any]) -> dict[str, Any]:
    def walk(item: Any) -> None:
        if isinstance(item, dict):
            for key, nested in item.items():
                normalized = str(key).strip().lower().replace("-", "_")
                if any(marker in normalized for marker in SENSITIVE_METADATA_MARKERS):
                    raise ValueError("metadata must not contain credential fields")
                walk(nested)
        elif isinstance(item, list):
            for nested in item:
                walk(nested)

    walk(value)
    return value


class StorageConnectorCredentials(BaseModel):
    """Write-only connector secrets; the complete object is encrypted at rest."""

    model_config = ConfigDict(extra="forbid")

    username: Optional[str] = Field(default=None, max_length=256)
    password: Optional[SecretStr] = Field(default=None, max_length=4096)
    bearer_token: Optional[SecretStr] = Field(default=None, max_length=8192)
    access_key_id: Optional[SecretStr] = Field(default=None, max_length=1024)
    secret_access_key: Optional[SecretStr] = Field(default=None, max_length=4096)
    session_token: Optional[SecretStr] = Field(default=None, max_length=8192)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_optional(value)

    def to_plain_dict(self) -> dict[str, str]:
        values: dict[str, str] = {}
        if self.username:
            values["username"] = self.username
        for field_name in (
            "password",
            "bearer_token",
            "access_key_id",
            "secret_access_key",
            "session_token",
        ):
            secret = getattr(self, field_name)
            if secret is not None and secret.get_secret_value():
                values[field_name] = secret.get_secret_value()
        return values

    def has_values(self) -> bool:
        return bool(self.to_plain_dict())


class StorageConnectorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    kind: StorageConnectorKind
    endpoint_url: str = Field(min_length=1, max_length=2048)
    bucket: Optional[str] = Field(default=None, max_length=255)
    base_path: Optional[str] = Field(default=None, max_length=1024)
    region: Optional[str] = Field(default=None, max_length=64)
    node_id: Optional[str] = Field(default=None, max_length=64)
    enabled: bool = True
    verify_tls: bool = True
    egress_allow_cidrs: list[str] = Field(default_factory=list)
    egress_allow_hostnames: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    credentials: Optional[StorageConnectorCredentials] = Field(
        default=None,
        description="Write-only credentials encrypted before persistence",
    )

    _normalize_name = field_validator("name")(_strip_required)
    _normalize_endpoint = field_validator("endpoint_url")(_normalize_endpoint_url)
    _normalize_path = field_validator("base_path")(_normalize_base_path)
    _normalize_egress_cidrs = field_validator("egress_allow_cidrs")(
        normalize_egress_cidrs
    )
    _normalize_egress_hostnames = field_validator("egress_allow_hostnames")(
        normalize_egress_hostnames
    )

    @field_validator("bucket", "region", "node_id")
    @classmethod
    def normalize_optional_fields(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_optional(value)

    _validate_metadata = field_validator("metadata")(_validate_public_metadata)

    @field_validator("bucket")
    @classmethod
    def validate_bucket(cls, value: Optional[str]) -> Optional[str]:
        value = _normalize_optional(value)
        if value is not None:
            decoded = unquote(value)
            if (
                decoded in {".", ".."}
                or "/" in decoded
                or "\\" in decoded
                or any(ord(char) < 32 for char in decoded)
            ):
                raise ValueError("bucket contains invalid characters")
        return value

    @model_validator(mode="after")
    def validate_kind_fields(self) -> "StorageConnectorCreate":
        if self.kind == StorageConnectorKind.S3 and not self.bucket:
            raise ValueError("bucket is required for s3 connectors")
        return self


class StorageConnectorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    kind: Optional[StorageConnectorKind] = None
    endpoint_url: Optional[str] = Field(default=None, min_length=1, max_length=2048)
    bucket: Optional[str] = Field(default=None, max_length=255)
    base_path: Optional[str] = Field(default=None, max_length=1024)
    region: Optional[str] = Field(default=None, max_length=64)
    node_id: Optional[str] = Field(default=None, max_length=64)
    enabled: Optional[bool] = None
    verify_tls: Optional[bool] = None
    egress_allow_cidrs: Optional[list[str]] = None
    egress_allow_hostnames: Optional[list[str]] = None
    metadata: Optional[dict[str, Any]] = None
    credentials: Optional[StorageConnectorCredentials] = Field(
        default=None,
        description="Write-only replacement; explicit null clears stored credentials",
    )

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: Optional[str]) -> Optional[str]:
        return _strip_required(value) if value is not None else None

    @field_validator("endpoint_url")
    @classmethod
    def normalize_endpoint(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_endpoint_url(value) if value is not None else None

    _normalize_path = field_validator("base_path")(_normalize_base_path)

    @field_validator("egress_allow_cidrs")
    @classmethod
    def normalize_egress_cidr_allowlist(
        cls,
        value: Optional[list[str]],
    ) -> Optional[list[str]]:
        return normalize_egress_cidrs(value) if value is not None else None

    @field_validator("egress_allow_hostnames")
    @classmethod
    def normalize_egress_hostname_allowlist(
        cls,
        value: Optional[list[str]],
    ) -> Optional[list[str]]:
        return normalize_egress_hostnames(value) if value is not None else None

    @field_validator("bucket", "region", "node_id")
    @classmethod
    def normalize_optional_fields(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_optional(value)

    @field_validator("metadata")
    @classmethod
    def validate_metadata(
        cls,
        value: Optional[dict[str, Any]],
    ) -> Optional[dict[str, Any]]:
        return _validate_public_metadata(value) if value is not None else None

    @field_validator("bucket")
    @classmethod
    def validate_bucket(cls, value: Optional[str]) -> Optional[str]:
        value = _normalize_optional(value)
        if value is not None:
            decoded = unquote(value)
            if (
                decoded in {".", ".."}
                or "/" in decoded
                or "\\" in decoded
                or any(ord(char) < 32 for char in decoded)
            ):
                raise ValueError("bucket contains invalid characters")
        return value


class StorageConnectorResponse(BaseModel):
    id: int
    connector_id: str
    name: str
    kind: StorageConnectorKind
    endpoint_url: str
    bucket: Optional[str] = None
    base_path: Optional[str] = None
    region: Optional[str] = None
    node_id: Optional[str] = None
    enabled: bool
    verify_tls: bool
    egress_allow_cidrs: list[str] = Field(default_factory=list)
    egress_allow_hostnames: list[str] = Field(default_factory=list)
    status: StorageConnectorStatus
    last_checked_at: Optional[datetime] = None
    last_error_code: Optional[str] = None
    last_latency_ms: Optional[float] = None
    capacity_total_bytes: Optional[int] = None
    capacity_available_bytes: Optional[int] = None
    capacity_used_bytes: Optional[int] = None
    has_credentials: bool
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class StorageConnectorTestResponse(BaseModel):
    connector_id: str
    kind: StorageConnectorKind
    status: StorageConnectorStatus
    checked_at: datetime
    latency_ms: float
    capacity_total_bytes: Optional[int] = None
    capacity_available_bytes: Optional[int] = None
    capacity_used_bytes: Optional[int] = None
    error_code: Optional[str] = None
