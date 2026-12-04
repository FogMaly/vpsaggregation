"""Persisted desired state and public schemas for the network domain wizard."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
import hashlib
import ipaddress
import re
import secrets
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from sqlalchemy import CheckConstraint, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_network_domain(value: str) -> str:
    """Return one conservative ASCII FQDN suitable for DNS and TLS automation."""
    domain = value.strip().lower().rstrip(".")
    if not domain or len(domain) > 253:
        raise ValueError("domain must contain at most 253 ASCII characters")
    if any(ord(character) > 127 for character in domain):
        raise ValueError("use the ASCII/punycode form for internationalized domains")
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        raise ValueError("domain must be a DNS name, not an IP address")
    labels = domain.split(".")
    if len(labels) < 2 or any(not _DOMAIN_LABEL.fullmatch(label) for label in labels):
        raise ValueError("domain must be a valid fully-qualified DNS name")
    if labels[-1].isdigit():
        raise ValueError("domain top-level label must not be numeric")
    return domain


class NetworkDomainState(str, Enum):
    DRAFT = "draft"
    DNS_PENDING = "dns_pending"
    DNS_APPLIED = "dns_applied"
    CERTIFICATE_PENDING = "certificate_pending"
    TLS_READY = "tls_ready"
    HEADSCALE_READY = "headscale_ready"
    CANARY = "canary"
    ACTIVE = "active"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class NetworkDomainConfigORM(Base):
    __tablename__ = "network_domain_configs"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_network_domain_configs_singleton"),
        CheckConstraint("revision > 0", name="ck_network_domain_configs_revision_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    desired_domain: Mapped[str] = mapped_column(String(253), nullable=False)
    dns_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(
        String(32), nullable=False, default=NetworkDomainState.DRAFT.value
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_preflight_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    last_preflight_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dns_credential_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    dns_credential_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dns_credential_hint: Mapped[str | None] = mapped_column(String(16), nullable=True)
    dns_credential_zone: Mapped[str | None] = mapped_column(String(253), nullable=True)
    credential_saved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    credential_saved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class NetworkDomainDNSMutationORM(Base):
    __tablename__ = "network_domain_dns_mutations"
    __table_args__ = (
        UniqueConstraint("mutation_id", name="uq_network_domain_dns_mutation_id"),
        UniqueConstraint("idempotency_key", name="uq_network_domain_dns_mutation_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mutation_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    zone: Mapped[str] = mapped_column(String(253), nullable=False)
    record_type: Mapped[str] = mapped_column(String(8), nullable=False, default="A")
    desired_content: Mapped[str] = mapped_column(String(64), nullable=False)
    desired_proxied: Mapped[bool] = mapped_column(nullable=False, default=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    before_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    after_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    provider_record_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NetworkDomainActivationORM(Base):
    """Durable, checkpointed activation intent for one immutable draft revision."""

    __tablename__ = "network_domain_activations"
    __table_args__ = (
        UniqueConstraint("activation_id", name="uq_network_domain_activation_id"),
        UniqueConstraint(
            "idempotency_key", name="uq_network_domain_activation_idempotency"
        ),
        CheckConstraint(
            "config_revision > 0",
            name="ck_network_domain_activation_revision_positive",
        ),
        CheckConstraint(
            "state IN ('pending', 'running', 'reconciliation_required', 'completed')",
            name="ck_network_domain_activation_state",
        ),
        CheckConstraint(
            "stage IN ('pending', 'dns_verified', 'tls_verified', "
            "'headscale_verified', 'completed')",
            name="ck_network_domain_activation_stage",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    activation_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    config_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    target_ip: Mapped[str] = mapped_column(String(15), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NetworkDomainDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str = Field(min_length=3, max_length=253)
    dns_provider: Literal["cloudflare", "manual"] = "cloudflare"

    @field_validator("domain")
    @classmethod
    def normalize_domain(cls, value: str) -> str:
        return normalize_network_domain(value)


class NetworkDomainDraftWrite(NetworkDomainDraft):
    expected_revision: int | None = Field(default=None, ge=1)


class DomainPreflightCheck(BaseModel):
    key: str
    label: str
    status: Literal["pass", "fail", "pending", "manual"]
    detail: str


class DomainPreflightResult(BaseModel):
    domain: str
    checked_at: datetime
    addresses: list[str]
    ready_for_draft: bool
    checks: list[DomainPreflightCheck]


class NetworkDomainActivationResponse(BaseModel):
    activation_id: str
    domain: str
    config_revision: int
    state: str
    stage: str
    error_code: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class NetworkDomainStatus(BaseModel):
    runtime_domain: str | None
    runtime_login_url: str | None
    desired_domain: str | None
    dns_provider: str | None
    state: str
    revision: int | None
    last_preflight: DomainPreflightResult | None
    automation_available: bool
    expected_target_ips: list[str]
    credential_configured: bool = False
    credential_hint: str | None = None
    credential_zone: str | None = None
    credential_saved_at: datetime | None = None
    activation: NetworkDomainActivationResponse | None = None
    activation_blockers: list[str]
    updated_at: datetime | None


class NetworkDomainDraftResponse(NetworkDomainStatus):
    saved: bool = True


class CloudflareCredentialWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_token: SecretStr = Field(min_length=20, max_length=256, repr=False)
    domain: str = Field(min_length=3, max_length=253)
    expected_revision: int = Field(ge=1)
    auth_material_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("domain")
    @classmethod
    def normalize_domain(cls, value: str) -> str:
        return normalize_network_domain(value)

    @field_validator("api_token")
    @classmethod
    def validate_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if raw != raw.strip() or not raw.isascii() or any(character.isspace() for character in raw):
            raise ValueError("Cloudflare token must be ASCII without whitespace")
        return value

    @model_validator(mode="after")
    def verify_auth_material_digest(self) -> "CloudflareCredentialWrite":
        observed = hashlib.sha256(
            self.api_token.get_secret_value().encode("utf-8")
        ).hexdigest()
        if not secrets.compare_digest(observed, self.auth_material_sha256):
            raise ValueError("Cloudflare token digest does not match the submitted token")
        return self


class CloudflareCredentialStatus(BaseModel):
    configured: bool = True
    hint: str
    zone: str
    saved_at: datetime


class NetworkDomainDNSPlan(BaseModel):
    domain: str
    zone: str
    record_type: Literal["A"] = "A"
    desired_content: str
    desired_proxied: bool = False
    observed: list[dict]
    action: Literal["create", "update", "none", "reconciliation_required"]
    ready: bool


class NetworkDomainDNSApply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(
        min_length=8,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
    )


class NetworkDomainActivationApply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(
        min_length=8,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
    )


class NetworkDomainDNSMutationResponse(BaseModel):
    mutation_id: str
    domain: str
    zone: str
    desired_content: str
    desired_proxied: bool
    state: str
    error_code: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
