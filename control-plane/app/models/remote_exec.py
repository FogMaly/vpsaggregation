"""
Remote root execution task model.
"""
from __future__ import annotations

from datetime import datetime
from typing import ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RemoteExecTaskORM(Base):
    __tablename__ = "remote_exec_tasks"
    __table_args__ = (
        Index(
            "uq_remote_exec_tasks_managed_enrollment_id",
            "managed_enrollment_id",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    exit_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    stdout: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    stderr: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False, default="admin")
    managed_enrollment_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
    )
    claim_token_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    claim_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        index=True,
    )
    result_digest: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class RemoteExecCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = Field(..., min_length=1, max_length=4000)
    timeout_seconds: int = Field(default=30, ge=1, le=300)


class RemoteExecResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Keep the API and database bounded before base64 decoding.  A 256 KiB
    # decoded cap leaves room for diagnostics without allowing a node token to
    # submit an unbounded request body.
    MAX_OUTPUT_B64_CHARS: ClassVar[int] = 349_528
    exit_code: int = Field(default=0, ge=-255, le=255)
    claim_token: Optional[str] = Field(
        default=None,
        min_length=32,
        max_length=128,
        pattern=r"^vpsrex\.v1\.[A-Za-z0-9_-]{32,96}$",
        repr=False,
    )
    stdout_b64: Optional[str] = Field(default=None, max_length=MAX_OUTPUT_B64_CHARS)
    stderr_b64: Optional[str] = Field(default=None, max_length=MAX_OUTPUT_B64_CHARS)
    error: Optional[str] = Field(default=None, max_length=2048)


class RemoteExecTaskResponse(BaseModel):
    id: int
    task_id: str
    node_id: str
    command: str
    status: str
    timeout_seconds: int
    exit_code: Optional[int]
    stdout: Optional[str]
    stderr: Optional[str]
    error: Optional[str]
    created_by: str
    created_at: datetime
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class RemoteExecAgentTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    command_b64: str
    timeout_seconds: int
    claim_token: str = Field(repr=False)
    claim_expires_at: datetime
