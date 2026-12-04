"""
Transfer request, download plan, and report models.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.agent.library_path import TargetFolderError, normalize_target_folder
from app.core.db import Base
from app.models.strategy import TransferStrategyWeights

MAX_TRANSFER_STREAMS = 256


class TransferRequestORM(Base):
    __tablename__ = "transfer_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    consumer_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    constraints_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requested_offset: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    requested_length: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_parallelism: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Optional readable placement on a storage consumer, e.g. "影视/2026" (see app.agent.library_path).
    target_folder: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)

    __table_args__ = (
        UniqueConstraint("consumer_id", "idempotency_key", name="uq_transfer_requests_consumer_idempotency"),
    )


LIVE_PLAN_PREDICATE = "status IN ('active', 'running', 'paused')"


class DownloadPlanORM(Base):
    __tablename__ = "download_plans"
    __table_args__ = (
        # At most one plan may be delivering a request at a time; concurrent
        # planners that slip past the request lock fail instead of duplicating
        # the download.
        Index(
            "uq_download_plans_live_request",
            "request_id",
            unique=True,
            postgresql_where=text(LIVE_PLAN_PREDICATE),
            sqlite_where=text(LIVE_PLAN_PREDICATE),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    consumer_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False, default="single_provider")
    selected_providers_json: Mapped[str] = mapped_column(Text, nullable=False)
    chunks_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    auth_tokens_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    total_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    requested_offset: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    requested_length: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    chunk_size: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    parallelism: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    progress_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    claimed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class TransferChunkORM(Base):
    __tablename__ = "transfer_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chunk_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("download_plans.plan_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    length: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    alternate_provider_ids_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    bytes_completed: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_code: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("plan_id", "ordinal", name="uq_transfer_chunks_plan_ordinal"),
    )


class TransferReportORM(Base):
    __tablename__ = "transfer_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    participant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    bytes_transferred: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    avg_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class TransferRequestBase(BaseModel):
    consumer_id: str
    content_hash: str = Field(..., min_length=8, max_length=128)
    constraints_json: Optional[str] = None
    requested_offset: int = Field(default=0, ge=0)
    requested_length: Optional[int] = Field(default=None, ge=0)
    priority: int = Field(default=0, ge=-100, le=100)
    max_parallelism: Optional[int] = Field(default=None, ge=1, le=MAX_TRANSFER_STREAMS)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)
    target_folder: Optional[str] = Field(default=None, max_length=255)
    status: str = "pending"
    expires_at: Optional[datetime] = None

    @field_validator("target_folder", mode="before")
    @classmethod
    def _normalize_target_folder(cls, value):
        try:
            return normalize_target_folder(value)
        except TargetFolderError as exc:
            raise ValueError(str(exc)) from exc


class TransferRequestCreate(TransferRequestBase):
    request_id: Optional[str] = None


class TransferRequestBySearchCreate(BaseModel):
    consumer_id: str
    query: str = Field(..., min_length=1)
    constraints_json: Optional[str] = None
    requested_offset: int = Field(default=0, ge=0)
    requested_length: Optional[int] = Field(default=None, ge=0)
    priority: int = Field(default=0, ge=-100, le=100)
    max_parallelism: Optional[int] = Field(default=None, ge=1, le=MAX_TRANSFER_STREAMS)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)
    request_id: Optional[str] = None
    require_exact: bool = False
    auto_plan: bool = True


class TransferRequestResponse(TransferRequestBase):
    id: int
    request_id: str
    file_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DownloadPlanBase(BaseModel):
    request_id: str
    consumer_id: str
    content_hash: str
    strategy: str = "single_provider"
    selected_providers_json: str
    chunks_json: Optional[str] = None
    auth_tokens_json: Optional[str] = None
    reason: Optional[str] = None
    total_bytes: int = Field(default=0, ge=0)
    requested_offset: int = Field(default=0, ge=0)
    requested_length: int = Field(default=0, ge=0)
    chunk_size: Optional[int] = Field(default=None, ge=1)
    parallelism: int = Field(default=1, ge=1)
    progress_bytes: int = Field(default=0, ge=0)
    claimed_by: Optional[str] = None
    lease_expires_at: Optional[datetime] = None
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=3, ge=1)
    status: str = "active"
    expires_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None


class DownloadPlanResponse(DownloadPlanBase):
    id: int
    plan_id: str
    file_name: Optional[str] = None
    # Readable library folder the consumer should file a verified full copy under.
    target_folder: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    # Tells consumers that this control plane accepts a chunk's progress from
    # any Provider planned for it and ignores late failures on completed
    # chunks, so they may steal and hedge chunks and report them as they land.
    chunk_reassignment: bool = True

    model_config = ConfigDict(from_attributes=True)


class TransferChunkResponse(BaseModel):
    id: int
    chunk_id: str
    plan_id: str
    ordinal: int
    offset: int
    length: int
    sha256: Optional[str] = None
    provider_id: str
    alternate_provider_ids_json: Optional[str] = None
    status: str
    bytes_completed: int
    attempt_count: int
    max_attempts: int
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class TransferPlanPreviewResponse(BaseModel):
    request_id: str
    content_hash: str
    file_size: int
    requested_offset: int
    requested_length: int
    strategy: str
    provider_ids: list[str] = Field(default_factory=list)
    chunk_size: int
    chunk_count: int
    parallelism: int
    reason: str
    rate_allocation: dict[str, object] = Field(default_factory=dict)


class TransferPlanClaimCreate(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=128)
    lease_seconds: Optional[int] = Field(default=None, ge=15, le=900)


class TransferChunkProgressCreate(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=128)
    bytes_completed: int = Field(..., ge=0)
    status: str = Field(default="in_progress", pattern="^(in_progress|completed|failed)$")
    attempt_scope: str = Field(default="chunk", pattern="^(endpoint|provider|chunk)$")
    attempt_id: str = Field(
        ...,
        min_length=16,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
    )
    provider_id: str = Field(..., min_length=1, max_length=64)
    endpoint_candidate_index: Optional[int] = Field(default=None, ge=0, le=7)
    resumed: bool = False
    error_code: Optional[str] = Field(default=None, max_length=128)
    error_message: Optional[str] = Field(default=None, max_length=2048)


class TransferChunkProgressBatchItem(TransferChunkProgressCreate):
    chunk_id: str = Field(..., min_length=1, max_length=128)


class TransferChunkProgressBatchCreate(BaseModel):
    items: list[TransferChunkProgressBatchItem] = Field(..., min_length=1, max_length=256)


class TransferChunkProgressBatchResponse(BaseModel):
    updated: int
    progress_bytes: int


class TransferPlanActionCreate(BaseModel):
    action: str = Field(..., pattern="^(pause|resume|cancel)$")


class TransferReportBase(BaseModel):
    plan_id: str
    participant_id: str
    bytes_transferred: int = Field(default=0, ge=0)
    duration_ms: Optional[int] = Field(default=None, ge=0)
    avg_mbps: Optional[float] = Field(default=None, ge=0)
    success: bool = False
    error_code: Optional[str] = None
    metadata_json: Optional[str] = None


class TransferReportCreate(TransferReportBase):
    plan_id: Optional[str] = None
    report_id: Optional[str] = None


class TransferReportResponse(TransferReportBase):
    id: int
    report_id: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TransferOverviewMetrics(BaseModel):
    request_count: int = 0
    planned_request_count: int = 0
    pending_request_count: int = 0
    completed_request_count: int = 0
    plan_count: int = 0
    active_plan_count: int = 0
    running_plan_count: int = 0
    paused_plan_count: int = 0
    completed_plan_count: int = 0
    failed_plan_count: int = 0
    cancelled_plan_count: int = 0
    report_count: int = 0
    success_report_count: int = 0
    failed_report_count: int = 0
    success_rate: Optional[float] = None
    bytes_transferred: int = 0
    avg_mbps: Optional[float] = None
    compatibility_mode: bool = False
    node_count: int = 0
    online_node_count: int = 0


class TransferFailureSummary(BaseModel):
    error_code: str
    count: int


class TransferProviderSummary(BaseModel):
    provider_id: str
    plan_count: int = 0
    report_count: int = 0
    success_report_count: int = 0
    failed_report_count: int = 0
    bytes_transferred: int = 0
    avg_mbps: Optional[float] = None
    success_rate: Optional[float] = None
    node_id: Optional[str] = None
    node_status: Optional[str] = None
    region: Optional[str] = None
    rtt_ms: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    compatibility_source: Optional[str] = None


class TransferCandidateProvider(BaseModel):
    provider_id: str
    inventory_id: str
    endpoint: str
    protocols: list[str] = Field(default_factory=list)
    score: float
    reason: str
    score_breakdown: dict = Field(default_factory=dict)
    region: Optional[str] = None
    node_status: Optional[str] = None
    rtt_ms: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    current_load: float = 0.0
    max_bandwidth_mbps: Optional[float] = None
    reputation_score: Optional[float] = None
    global_reputation_score: Optional[float] = None


class TransferRejectedProvider(BaseModel):
    provider_id: str
    inventory_id: str
    reason_code: str
    reason: str
    detail: dict = Field(default_factory=dict)
    region: Optional[str] = None
    node_status: Optional[str] = None
    protocols: list[str] = Field(default_factory=list)
    current_load: float = 0.0
    max_bandwidth_mbps: Optional[float] = None
    cooldown_until: Optional[datetime] = None
    expires_at: Optional[datetime] = None


class TransferCandidateImpact(BaseModel):
    original_top_provider_id: Optional[str] = None
    preview_top_provider_id: Optional[str] = None
    changed: bool = False
    score_delta: float = 0.0


class TransferCandidateResponse(BaseModel):
    request_id: str
    content_hash: str
    selected_provider_id: Optional[str] = None
    candidates: list[TransferCandidateProvider] = Field(default_factory=list)
    rejected: list[TransferRejectedProvider] = Field(default_factory=list)
    preview_impact: Optional[TransferCandidateImpact] = None


class TransferCandidatePreviewCreate(BaseModel):
    weights: TransferStrategyWeights = Field(default_factory=TransferStrategyWeights)


class TransferStrategyImpactItem(BaseModel):
    request_id: str
    content_hash: str
    original_top_provider_id: Optional[str] = None
    preview_top_provider_id: Optional[str] = None
    changed: bool = False
    score_delta: float = 0.0
    candidate_count: int = 0
    rejected_count: int = 0
    error: Optional[str] = None


class TransferStrategyImpactResponse(BaseModel):
    checked_count: int = 0
    comparable_count: int = 0
    changed_count: int = 0
    unchanged_count: int = 0
    no_candidate_count: int = 0
    error_count: int = 0
    changed_ratio: float = 0.0
    risk_level: str = "low"
    risk_reason: str = "No comparable requests changed top provider"
    items: list[TransferStrategyImpactItem] = Field(default_factory=list)


class TransferOverviewResponse(BaseModel):
    metrics: TransferOverviewMetrics
    failures: list[TransferFailureSummary] = Field(default_factory=list)
    providers: list[TransferProviderSummary] = Field(default_factory=list)
    recent_requests: list[TransferRequestResponse] = Field(default_factory=list)
    recent_plans: list[DownloadPlanResponse] = Field(default_factory=list)
    recent_reports: list[TransferReportResponse] = Field(default_factory=list)
