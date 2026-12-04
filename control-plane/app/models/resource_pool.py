"""Normalized resource pools, memberships, and node capability models."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ResourcePoolType(str, Enum):
    """Resource classes understood by the first-stage scheduler model."""

    COMPUTE = "compute"
    STORAGE = "storage"
    EGRESS = "egress"
    RELAY = "relay"
    CUSTOM = "custom"


RESOURCE_POOL_TYPE_CHECK = "pool_type IN ('compute', 'storage', 'egress', 'relay', 'custom')"
CAPABILITY_TYPE_CHECK = "capability_type IN ('compute', 'storage', 'egress', 'relay', 'custom')"


class ResourcePoolORM(Base):
    __tablename__ = "resource_pools"
    __table_args__ = (
        CheckConstraint(RESOURCE_POOL_TYPE_CHECK, name="ck_resource_pools_pool_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pool_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    pool_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    scheduling_weight: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


class ResourcePoolMemberORM(Base):
    __tablename__ = "resource_pool_members"
    __table_args__ = (
        UniqueConstraint("pool_id", "node_id", name="uq_resource_pool_members_pool_node"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pool_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("resource_pools.pool_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.node_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    allocation_ratio: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


class NodeCapabilityORM(Base):
    __tablename__ = "node_capabilities"
    __table_args__ = (
        UniqueConstraint(
            "node_id",
            "capability_type",
            "capability_key",
            name="uq_node_capabilities_node_type_key",
        ),
        CheckConstraint(CAPABILITY_TYPE_CHECK, name="ck_node_capabilities_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.node_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    capability_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    capability_key: Mapped[str] = mapped_column(String(64), nullable=False)
    capacity_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    available_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="manual")
    attributes_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    observed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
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


class ResourcePoolCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    pool_type: ResourcePoolType
    description: Optional[str] = Field(default=None, max_length=2000)
    enabled: bool = True
    scheduling_weight: int = Field(default=100, ge=1, le=1000)
    metadata: dict[str, Any] = Field(default_factory=dict)

    _normalize_name = field_validator("name")(_strip_required)


class ResourcePoolUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    pool_type: Optional[ResourcePoolType] = None
    description: Optional[str] = Field(default=None, max_length=2000)
    enabled: Optional[bool] = None
    scheduling_weight: Optional[int] = Field(default=None, ge=1, le=1000)
    metadata: Optional[dict[str, Any]] = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: Optional[str]) -> Optional[str]:
        return _strip_required(value) if value is not None else None


class ResourcePoolResponse(BaseModel):
    id: int
    pool_id: str
    name: str
    pool_type: ResourcePoolType
    description: Optional[str] = None
    enabled: bool
    scheduling_weight: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class ResourcePoolMemberUpsert(BaseModel):
    priority: int = Field(default=0, ge=-1000, le=1000)
    allocation_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    enabled: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResourcePoolMemberResponse(BaseModel):
    id: int
    pool_id: str
    node_id: str
    priority: int
    allocation_ratio: float
    enabled: bool
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class NodeCapabilityUpsert(BaseModel):
    capacity_value: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    available_value: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    unit: Optional[str] = Field(default=None, min_length=1, max_length=32)
    enabled: bool = True
    source: str = Field(default="manual", min_length=1, max_length=64)
    attributes: dict[str, Any] = Field(default_factory=dict)
    observed_at: Optional[datetime] = None

    @field_validator("unit", "source")
    @classmethod
    def normalize_text(cls, value: Optional[str]) -> Optional[str]:
        return _strip_required(value) if value is not None else None

    @model_validator(mode="after")
    def validate_available_capacity(self) -> "NodeCapabilityUpsert":
        if (
            self.capacity_value is not None
            and self.available_value is not None
            and self.available_value > self.capacity_value
        ):
            raise ValueError("available_value must not exceed capacity_value")
        return self


class NodeCapabilityResponse(BaseModel):
    id: int
    node_id: str
    capability_type: ResourcePoolType
    capability_key: str
    capacity_value: Optional[float] = None
    available_value: Optional[float] = None
    unit: Optional[str] = None
    enabled: bool
    source: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    observed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
