"""Durable two-hop distribution tasks; roles belong to a task, not a region."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import CheckConstraint, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

NodeID = Annotated[
    str,
    StringConstraints(
        min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@-]*$"
    ),
]


class DistributionTaskORM(Base):
    __tablename__ = "distribution_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('seeding','publishing','delivering','completed','failed')",
            name="ck_distribution_status",
        ),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 33554432", name="ck_distribution_size"
        ),
    )
    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(256))
    content_hash: Mapped[str] = mapped_column(String(71))
    size_bytes: Mapped[int] = mapped_column(Integer)
    source_node_id: Mapped[str] = mapped_column(String(64))
    consumer_id: Mapped[str] = mapped_column(String(64))
    primary_node_id: Mapped[str] = mapped_column(String(64), index=True)
    seed_request_id: Mapped[str] = mapped_column(String(64), unique=True)
    delivery_request_id: Mapped[str] = mapped_column(String(64), unique=True)
    selection_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class DistributionPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_node_id: NodeID
    consumer_id: NodeID
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    resource_pool_id: NodeID | None = None
    exclude_node_ids: list[NodeID] = Field(default_factory=list, max_length=100)


class DistributionCreate(DistributionPreview):
    idempotency_key: str = Field(min_length=1, max_length=128)


class DistributionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    task_id: str
    content_hash: str
    size_bytes: int
    source_node_id: str
    consumer_id: str
    primary_node_id: str
    seed_request_id: str
    delivery_request_id: str
    status: str
    error_code: str | None
    selection_json: str
    created_at: datetime
    expires_at: datetime
