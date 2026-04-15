"""
Node (VPS) model for database ORM and Pydantic schemas.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.enums import NodeStatus


# SQLAlchemy ORM Model
class NodeORM(Base):
    __tablename__ = "nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    region: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[NodeStatus] = mapped_column(String(32), nullable=False, default=NodeStatus.ACTIVE)

    # Heartbeat metrics
    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rtt_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    packet_loss_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cpu_usage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    memory_usage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    free_bandwidth_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Role and priority
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="worker")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Metadata
    tags: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


# Pydantic Schemas
class NodeBase(BaseModel):
    node_id: str
    name: str
    ip_address: str
    region: str
    role: str = "worker"
    priority: int = 0
    tags: Optional[str] = None


class NodeCreate(NodeBase):
    pass


class NodeUpdate(BaseModel):
    name: Optional[str] = None
    ip_address: Optional[str] = None
    region: Optional[str] = None
    status: Optional[NodeStatus] = None
    role: Optional[str] = None
    priority: Optional[int] = None
    tags: Optional[str] = None


class NodeHeartbeatUpdate(BaseModel):
    rtt_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    cpu_usage_pct: Optional[float] = None
    memory_usage_pct: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None


class NodeResponse(NodeBase):
    id: int
    status: NodeStatus
    last_heartbeat_at: Optional[datetime]
    rtt_ms: Optional[float]
    packet_loss_pct: Optional[float]
    cpu_usage_pct: Optional[float]
    memory_usage_pct: Optional[float]
    free_bandwidth_mbps: Optional[float]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
