"""
Runtime (traffic routing) model.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel
from sqlalchemy import DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.enums import RuntimeStatus


class RuntimeORM(Base):
    __tablename__ = "runtimes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    runtime_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    source_node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[RuntimeStatus] = mapped_column(String(32), nullable=False, default=RuntimeStatus.STANDBY)

    # Performance metrics
    current_latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    current_bandwidth_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class RuntimeBase(BaseModel):
    runtime_id: str
    name: str
    source_node_id: str
    target_node_id: str


class RuntimeCreate(RuntimeBase):
    pass


class RuntimeUpdate(BaseModel):
    name: Optional[str] = None
    status: Optional[RuntimeStatus] = None
    current_latency_ms: Optional[float] = None
    current_bandwidth_mbps: Optional[float] = None


class RuntimeResponse(RuntimeBase):
    id: int
    status: RuntimeStatus
    current_latency_ms: Optional[float]
    current_bandwidth_mbps: Optional[float]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
