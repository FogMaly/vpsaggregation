"""
File manifest and provider inventory models.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.file_access_policy import (
    canonical_allowed_file_principals,
    canonical_required_file_posture,
    validate_file_principal,
    validate_file_trust_domain,
)


class FileManifestORM(Base):
    __tablename__ = "file_manifests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    content_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True, index=True)
    mime_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    chunk_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    chunk_hashes_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    owner_principal: Mapped[str] = mapped_column(
        String(320), nullable=False, default="node:system"
    )
    trust_domain: Mapped[str] = mapped_column(String(253), nullable=False, default="default")
    allowed_principals_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    required_posture_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProviderInventoryORM(Base):
    __tablename__ = "provider_inventory"
    __table_args__ = (
        UniqueConstraint(
            "provider_id",
            "content_hash",
            name="uq_provider_inventory_provider_content",
        ),
        CheckConstraint(
            "status <> 'available' OR ("
            "declared_sequence IS NOT NULL AND "
            "declared_release_sha256 IS NOT NULL AND "
            "declared_process_id IS NOT NULL AND "
            "declared_process_started_at_unix IS NOT NULL)",
            name="ck_provider_inventory_available_generation",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inventory_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    available_chunks_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    protocols: Mapped[str] = mapped_column(String(256), nullable=False, default="http_range")
    endpoint_hint: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    max_bandwidth_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    current_load: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reputation_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, index=True)
    last_failure_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    cooldown_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="available", index=True)
    unavailable_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    unavailable_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    declared_sequence: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    declared_release_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    declared_process_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    declared_process_started_at_unix: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)


class ProviderReputationORM(Base):
    __tablename__ = "provider_reputation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reputation_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, index=True)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_failure_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class FileManifestBase(BaseModel):
    content_hash: str = Field(..., min_length=8, max_length=128)
    size_bytes: int = Field(..., ge=0)
    file_name: Optional[str] = None
    mime_type: Optional[str] = None
    chunk_size: Optional[int] = Field(default=None, ge=1)
    chunk_hashes_json: Optional[str] = None
    created_by: str = "system"
    owner_principal: Optional[str] = None
    trust_domain: str = "default"
    allowed_principals_json: Optional[str] = None
    required_posture_json: str = "{}"
    metadata_json: Optional[str] = None

    @field_validator("owner_principal")
    @classmethod
    def validate_owner_principal(cls, value: Optional[str]) -> Optional[str]:
        return validate_file_principal(value) if value is not None else None

    @field_validator("trust_domain")
    @classmethod
    def validate_trust_domain(cls, value: str) -> str:
        return validate_file_trust_domain(value)

    @field_validator("allowed_principals_json")
    @classmethod
    def validate_allowed_principals(cls, value: Optional[str]) -> Optional[str]:
        return canonical_allowed_file_principals(value) if value is not None else None

    @field_validator("required_posture_json")
    @classmethod
    def validate_required_posture(cls, value: str) -> str:
        return canonical_required_file_posture(value)


class FileManifestCreate(FileManifestBase):
    pass


class FileManifestResponse(FileManifestBase):
    id: int
    owner_principal: str
    allowed_principals_json: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class FileNodeAccessMutation(BaseModel):
    """One exact node principal to add to or remove from a manifest ACL."""

    model_config = ConfigDict(extra="forbid")

    consumer_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,63}$",
    )


class FileAccessPolicyResponse(BaseModel):
    content_hash: str
    owner_principal: str
    trust_domain: str
    allowed_principals: list[str]
    updated_at: datetime


class ProviderInventoryBase(BaseModel):
    provider_id: str
    content_hash: str = Field(..., min_length=8, max_length=128)
    available_chunks_json: Optional[str] = None
    protocols: str = "http_range"
    endpoint_hint: Optional[str] = None
    max_bandwidth_mbps: Optional[float] = Field(default=None, ge=0)
    current_load: float = Field(default=0.0, ge=0)
    failure_count: int = Field(default=0, ge=0)
    success_count: int = Field(default=0, ge=0)
    reputation_score: float = Field(default=1.0, ge=0, le=1)
    last_failure_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    cooldown_until: Optional[datetime] = None
    status: str = "available"
    metadata_json: Optional[str] = None
    expires_at: Optional[datetime] = None


class ProviderInventoryDeclarationBase(BaseModel):
    """Fields a Provider process is authoritative to declare.

    Success/failure counters, reputation, timestamps, and cooldown are omitted
    on purpose.  Those values are control-plane observations and accepting
    them from a Provider would let it erase failures or bias scheduling.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    content_hash: str = Field(..., min_length=8, max_length=128)
    available_chunks_json: Optional[str] = None
    protocols: str = Field(default="http_range", min_length=1, max_length=256)
    endpoint_hint: Optional[str] = Field(default=None, max_length=512)
    max_bandwidth_mbps: Optional[float] = Field(default=None, ge=0)
    current_load: float = Field(default=0.0, ge=0)
    status: Literal["available", "unavailable"] = "available"
    metadata_json: Optional[str] = None
    expires_at: Optional[datetime] = None


class ProviderInventoryCreate(ProviderInventoryDeclarationBase):
    provider_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    data_plane_sequence: Optional[StrictInt] = Field(default=None, ge=0, le=(1 << 63) - 1)
    data_plane_release_sha256: Optional[str] = Field(
        default=None,
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )
    data_plane_process_id: Optional[StrictInt] = Field(default=None, gt=0, le=(1 << 31) - 1)
    data_plane_process_started_at_unix: Optional[StrictInt] = Field(
        default=None,
        gt=0,
        le=(1 << 63) - 1,
    )

    @model_validator(mode="after")
    def validate_data_plane_generation(self) -> "ProviderInventoryCreate":
        fields = (
            self.data_plane_sequence,
            self.data_plane_release_sha256,
            self.data_plane_process_id,
            self.data_plane_process_started_at_unix,
        )
        if any(value is not None for value in fields) and not all(
            value is not None for value in fields
        ):
            raise ValueError("data-plane generation fields must be supplied together")
        return self


class ProviderInventoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    available_chunks_json: Optional[str] = None
    protocols: Optional[str] = Field(default=None, min_length=1, max_length=256)
    endpoint_hint: Optional[str] = Field(default=None, max_length=512)
    max_bandwidth_mbps: Optional[float] = Field(default=None, ge=0)
    current_load: Optional[float] = Field(default=None, ge=0)
    status: Optional[Literal["available", "unavailable"]] = None
    metadata_json: Optional[str] = None
    expires_at: Optional[datetime] = None

    @model_validator(mode="after")
    def reject_null_required_columns(self) -> "ProviderInventoryUpdate":
        for field in ("protocols", "current_load", "status"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class ProviderInventoryResponse(ProviderInventoryBase):
    id: int
    inventory_id: str
    unavailable_reason: Optional[str] = None
    unavailable_at: Optional[datetime] = None
    declared_sequence: Optional[int] = None
    declared_release_sha256: Optional[str] = None
    declared_process_id: Optional[int] = None
    declared_process_started_at_unix: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProviderReputationBase(BaseModel):
    provider_id: str
    success_count: int = Field(default=0, ge=0)
    failure_count: int = Field(default=0, ge=0)
    reputation_score: float = Field(default=1.0, ge=0, le=1)
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None


class ProviderReputationResponse(ProviderReputationBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProviderProfileResponse(BaseModel):
    provider_id: str
    node_id: Optional[str] = None
    is_registered_node: bool = False
    node_status: Optional[str] = None
    region: Optional[str] = None
    rtt_ms: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    inventory_count: int = 0
    available_inventory_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    success_rate: Optional[float] = None
    reputation_score: float = 1.0
    effective_reputation_score: float = 1.0
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    reason: str = "profile"


class ProviderAvailabilitySummary(BaseModel):
    provider_id: str
    endpoint_hint: Optional[str] = None
    protocols: str = "http_range"
    max_bandwidth_mbps: Optional[float] = None
    current_load: float = 0.0
    failure_count: int = 0
    success_count: int = 0
    reputation_score: float = 1.0
    global_reputation_score: Optional[float] = None
    cooldown_until: Optional[datetime] = None
    node_status: Optional[str] = None
    region: Optional[str] = None
    rtt_ms: Optional[float] = None
    score: float = 0.0
    reason: str = "available"


class FileAvailabilityResponse(BaseModel):
    manifest: FileManifestResponse
    available_provider_count: int = 0
    best_provider: Optional[ProviderAvailabilitySummary] = None
    providers: list[ProviderAvailabilitySummary] = []


class StorageBackupFileSummary(BaseModel):
    content_hash: str
    file_name: Optional[str] = None
    size_bytes: int = 0
    replica_count: int = 0
    available_replica_count: int = 0
    backup_state: str = "missing"
    last_seen_at: Optional[datetime] = None
    source_type: str = "file"
    node_id: Optional[str] = None
    region: Optional[str] = None
    provider_ids: list[str] = Field(default_factory=list)


class StorageOverviewMetrics(BaseModel):
    file_count: int = 0
    total_size_bytes: int = 0
    inventory_count: int = 0
    available_inventory_count: int = 0
    backed_up_file_count: int = 0
    missing_backup_count: int = 0
    single_replica_count: int = 0
    replicated_file_count: int = 0
    bytes_transferred: int = 0
    backup_coverage: float = 0.0
    compatibility_mode: bool = False
    storage_node_count: int = 0


class StorageOverviewResponse(BaseModel):
    metrics: StorageOverviewMetrics = Field(default_factory=StorageOverviewMetrics)
    files: list[StorageBackupFileSummary] = Field(default_factory=list)


class StorageBackendResponse(BaseModel):
    backend: str = "internal"
    mode: str = "internal"
    configured: bool = False
    credential_encryption_configured: bool = False
    endpoint_url: Optional[str] = None
    public_endpoint_url: Optional[str] = None
    region: Optional[str] = None
    bucket: Optional[str] = None
    device_id: Optional[str] = None
    device_label: Optional[str] = None
    force_path_style: bool = True
    min_replicas: int = 2
    preferred_backends: list[str] = Field(default_factory=list)
    api: str = "internal"
    recommendation: str = "Configure Garage first; SeaweedFS and MinIO can be used through S3-compatible endpoints."
