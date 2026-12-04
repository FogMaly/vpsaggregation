"""
Ingress configuration model.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.enums import IngressStatus


class IngressORM(Base):
    __tablename__ = "ingresses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ingress_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    path: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    target_node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[IngressStatus] = mapped_column(String(32), nullable=False, default=IngressStatus.PENDING)

    # Configuration
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ttl_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class IngressBase(BaseModel):
    ingress_id: str
    path: str
    target_node_id: str
    priority: int = 0
    ttl_seconds: int = 120
    metadata_json: Optional[str] = None


class IngressCreate(IngressBase):
    pass


class IngressUpdate(BaseModel):
    target_node_id: Optional[str] = None
    status: Optional[IngressStatus] = None
    priority: Optional[int] = None
    ttl_seconds: Optional[int] = None
    metadata_json: Optional[str] = None


class IngressResponse(IngressBase):
    id: int
    status: IngressStatus
    created_at: datetime
    updated_at: datetime
    expires_at: Optional[datetime]

    model_config = ConfigDict(from_attributes=True)
