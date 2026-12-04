"""Authoritative data-plane liveness and generation contracts.

The node credential proves *which* node sent a report.  The fields in this
module describe what that process says it is doing; they never grant a node a
provider role.  Provider authority is derived from the storage enrollment
tables and a current inventory declaration.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


DataPlaneState = Literal["disabled", "starting", "healthy", "degraded", "failed"]
_STATES_SQL = "('disabled', 'starting', 'healthy', 'degraded', 'failed')"


class NodeDataPlaneStatusORM(Base):
    """One current status row per enrolled node data-plane process."""

    __tablename__ = "node_data_plane_status"
    __table_args__ = (
        CheckConstraint("sequence >= 0", name="ck_node_data_plane_status_sequence"),
        CheckConstraint("process_id > 0", name="ck_node_data_plane_status_process_id"),
        CheckConstraint("process_started_at_unix > 0", name="ck_node_data_plane_status_process_started"),
        CheckConstraint(f"provider_status IN {_STATES_SQL}", name="ck_node_data_plane_status_provider_state"),
        CheckConstraint(f"consumer_status IN {_STATES_SQL}", name="ck_node_data_plane_status_consumer_state"),
        CheckConstraint(f"promotion_status IN {_STATES_SQL}", name="ck_node_data_plane_status_promotion_state"),
        UniqueConstraint("node_id", name="uq_node_data_plane_status_node"),
        Index("ix_node_data_plane_status_received", "server_received_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.node_id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    release_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    process_id: Mapped[int] = mapped_column(Integer, nullable=False)
    process_started_at_unix: Mapped[int] = mapped_column(BigInteger, nullable=False)
    observed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    server_received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    modes_json: Mapped[str] = mapped_column(String(128), nullable=False, default="[]")
    reported_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    provider_status: Mapped[str] = mapped_column(String(16), nullable=False, default="disabled")
    consumer_status: Mapped[str] = mapped_column(String(16), nullable=False, default="disabled")
    promotion_status: Mapped[str] = mapped_column(String(16), nullable=False, default="disabled")
    provider_verified_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    consumer_verified_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    promotion_verified_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    provider_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    consumer_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    promotion_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    stale_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class NodeDataPlaneStatusReport(BaseModel):
    """Strict node-to-control-plane heartbeat body.

    There is deliberately no ``node_id``, credential, path, or free-form
    error field.  The authenticated node identity comes only from the node
    credential.  ``observed_at_unix`` is diagnostic and the service bounds its
    skew; server receipt time remains authoritative for freshness.
    """

    model_config = ConfigDict(extra="forbid")

    sequence: StrictInt = Field(ge=0, le=(1 << 63) - 1)
    release_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    process_id: StrictInt = Field(gt=0, le=(1 << 31) - 1)
    process_started_at_unix: StrictInt = Field(gt=0, le=(1 << 63) - 1)
    observed_at_unix: Optional[StrictInt] = Field(default=None, ge=0, le=(1 << 63) - 1)
    modes: list[str] = Field(default_factory=list, max_length=3)
    reported_up: StrictBool = True
    provider_status: DataPlaneState = "disabled"
    consumer_status: DataPlaneState = "disabled"
    promotion_status: DataPlaneState = "disabled"

    @field_validator("release_sha256")
    @classmethod
    def normalize_release(cls, value: str) -> str:
        return value.lower()

    @field_validator("modes")
    @classmethod
    def validate_modes(cls, value: list[str]) -> list[str]:
        normalized = [str(item).strip().lower() for item in value]
        if len(set(normalized)) != len(normalized):
            raise ValueError("modes must not contain duplicates")
        if not set(normalized).issubset({"provider", "consumer", "promotion"}):
            raise ValueError("modes contains an unsupported value")
        return sorted(normalized)

    @field_validator("provider_status")
    @classmethod
    def provider_requires_mode(cls, value: DataPlaneState, info) -> DataPlaneState:
        modes = set(info.data.get("modes") or [])
        if "provider" not in modes and value != "disabled":
            raise ValueError("provider_status must be disabled without provider mode")
        return value

    @field_validator("consumer_status")
    @classmethod
    def consumer_requires_mode(cls, value: DataPlaneState, info) -> DataPlaneState:
        modes = set(info.data.get("modes") or [])
        if "consumer" not in modes and value != "disabled":
            raise ValueError("consumer_status must be disabled without consumer mode")
        return value

    @field_validator("promotion_status")
    @classmethod
    def promotion_requires_mode(cls, value: DataPlaneState, info) -> DataPlaneState:
        modes = set(info.data.get("modes") or [])
        if "promotion" not in modes and value != "disabled":
            raise ValueError("promotion_status must be disabled without promotion mode")
        return value


class NodeDataPlaneStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    node_id: str
    sequence: int
    release_sha256: str
    process_id: int
    process_started_at_unix: int
    observed_at: Optional[datetime] = None
    server_received_at: datetime
    modes: list[str] = Field(default_factory=list)
    reported_up: bool
    provider_status: DataPlaneState
    consumer_status: DataPlaneState
    promotion_status: DataPlaneState
    provider_verified_up: bool
    consumer_verified_up: bool
    promotion_verified_up: bool
    provider_verified_at: Optional[datetime] = None
    consumer_verified_at: Optional[datetime] = None
    promotion_verified_at: Optional[datetime] = None
    stale_at: Optional[datetime] = None
