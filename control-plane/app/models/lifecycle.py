"""Durable outbox records for provider-backed identity and node lifecycle changes."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LifecycleMutationState(str, Enum):
    PENDING = "pending"
    APPLYING = "applying"
    PROVIDER_APPLIED = "provider_applied"
    COMPLETED = "completed"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class LifecycleOperation(str, Enum):
    IDENTITY_REVOKE = "identity_revoke"
    NODE_DISABLE = "node_disable"
    NODE_REJECT = "node_reject"
    NODE_DELETE = "node_delete"


class LifecycleMutationGuardORM(Base):
    """Persistent per-node guard shared by identity and node lifecycle changes."""

    __tablename__ = "lifecycle_mutation_guards"

    resource_key: Mapped[str] = mapped_column(String(192), primary_key=True)
    active_mutation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class LifecycleMutationORM(Base):
    """One provider-backed mutation, retained even when its node is deleted."""

    __tablename__ = "lifecycle_mutations"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_lifecycle_mutation_idempotency"),
        Index("ix_lifecycle_mutations_status_created", "status", "created_at"),
        Index("ix_lifecycle_mutations_node_created", "node_id", "created_at"),
        Index("ix_lifecycle_mutations_resource", "resource_type", "resource_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mutation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(16), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=LifecycleMutationState.PENDING.value
    )
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_targets_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    provider_progress_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    provider_observation_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    provider_applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class LifecycleProviderTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_key: str
    kind: str
    local_id: str
    provider: str
    provider_resource_id: str


class LifecycleMutationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mutation_id: str
    resource_type: str
    resource_id: str
    node_id: str
    operation: LifecycleOperation
    status: LifecycleMutationState
    actor: str
    idempotency_key: str
    provider_targets: list[LifecycleProviderTarget]
    provider_progress: dict[str, Any]
    error_code: str | None
    error_message: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    provider_applied_at: datetime | None
    completed_at: datetime | None
    reconciled_at: datetime | None
