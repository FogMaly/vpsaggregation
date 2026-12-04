"""
Decision (routing decision) model.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.enums import DecisionType


class DecisionORM(Base):
    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    decision_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    decision_type: Mapped[DecisionType] = mapped_column(String(32), nullable=False)

    # Context
    ingress_path: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    selected_node_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    previous_node_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Reasoning
    score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Metadata
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class DecisionBase(BaseModel):
    decision_id: str
    decision_type: DecisionType
    ingress_path: Optional[str] = None
    selected_node_id: Optional[str] = None
    previous_node_id: Optional[str] = None
    score: Optional[float] = None
    reason: Optional[str] = None
    created_by: str = "system"
    expires_at: Optional[datetime] = None


class DecisionCreate(DecisionBase):
    pass


class DecisionResponse(DecisionBase):
    id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
