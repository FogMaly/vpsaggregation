"""
Transfer scheduling strategy version models.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class TransferStrategyORM(Base):
    __tablename__ = "transfer_strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    weight_health: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    weight_bandwidth: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    weight_latency: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    weight_load: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    weight_reputation: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    weight_priority: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    source_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    activated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class TransferStrategyAuditORM(Base):
    __tablename__ = "transfer_strategy_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    previous_strategy_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(64), nullable=False, default="operator")
    detail_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class TransferStrategyWeights(BaseModel):
    health: float = Field(default=1.0, ge=0, le=2)
    bandwidth: float = Field(default=1.0, ge=0, le=2)
    latency: float = Field(default=1.0, ge=0, le=2)
    load: float = Field(default=1.0, ge=0, le=2)
    reputation: float = Field(default=1.0, ge=0, le=2)
    priority: float = Field(default=1.0, ge=0, le=2)


class TransferStrategyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="strategy draft", min_length=1, max_length=128)
    weights: TransferStrategyWeights = Field(default_factory=TransferStrategyWeights)
    source_json: Optional[str] = None
    notes: Optional[str] = None
    activate: bool = False


class TransferStrategyResponse(BaseModel):
    id: int
    strategy_id: str
    name: str
    version: int
    is_active: bool
    weights: TransferStrategyWeights
    source_json: Optional[str] = None
    notes: Optional[str] = None
    created_by: str
    created_at: datetime
    activated_at: Optional[datetime] = None


class TransferStrategyAuditResponse(BaseModel):
    id: int
    audit_id: str
    action: str
    strategy_id: Optional[str] = None
    previous_strategy_id: Optional[str] = None
    actor: str
    detail_json: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TransferStrategyListResponse(BaseModel):
    active_strategy_id: Optional[str] = None
    rollback_strategy_id: Optional[str] = None
    strategies: list[TransferStrategyResponse] = Field(default_factory=list)
    audits: list[TransferStrategyAuditResponse] = Field(default_factory=list)
