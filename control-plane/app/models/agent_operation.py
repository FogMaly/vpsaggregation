"""Audited external Agent intent and approval models."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Annotated

from app.core.db import Base


class AgentIntentKind(str, Enum):
    DIAGNOSIS = "diagnosis"
    POLICY_PROPOSE = "policy_propose"
    ROUTE_CHANGE = "route_change"


class AgentOperationState(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentOperationORM(Base):
    __tablename__ = "agent_operations"
    __table_args__ = (
        UniqueConstraint("agent_id", "idempotency_key", name="uq_agent_operation_idempotency"),
        Index("ix_agent_operations_state_requested", "state", "requested_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    risk: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    parameters_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    requested_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AgentIntentBudgetORM(Base):
    """Atomic per-Agent hourly intent budget shared by every API replica."""

    __tablename__ = "agent_intent_budgets"
    __table_args__ = (
        UniqueConstraint(
            "agent_id",
            "window_start",
            name="uq_agent_intent_budget_window",
        ),
        Index("ix_agent_intent_budgets_window_start", "window_start"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    window_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


class AgentIntentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: AgentIntentKind
    target_id: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
    ] = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=8, max_length=1000)
    idempotency_key: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=8,
            max_length=128,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
        ),
    ]

    @field_validator("parameters")
    @classmethod
    def bound_parameters(cls, value: dict[str, Any]) -> dict[str, Any]:
        serialized = __import__("json").dumps(value, separators=(",", ":"))
        if len(serialized.encode()) > 16 * 1024:
            raise ValueError("intent parameters exceed 16 KiB")
        forbidden = ("token", "secret", "password", "credential", "auth_key", "private_key")

        def inspect(item: Any) -> None:
            if isinstance(item, dict):
                for key, nested in item.items():
                    normalized = str(key).lower()
                    if any(marker in normalized for marker in forbidden):
                        raise ValueError("intent parameters must not contain credentials")
                    inspect(nested)
            elif isinstance(item, list):
                for nested in item:
                    inspect(nested)

        inspect(value)
        return value


class AgentOperationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    agent_id: str
    kind: AgentIntentKind
    risk: str
    target_id: str | None
    parameters: dict[str, Any]
    reason: str
    idempotency_key: str
    state: AgentOperationState
    requested_at: datetime
    approved_by: str | None
    approved_at: datetime | None
    completed_at: datetime | None
    result: dict[str, Any]
    error_code: str | None
