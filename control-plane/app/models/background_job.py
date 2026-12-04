"""Durable control jobs and their per-resource execution authority."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class BackgroundJobORM(Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED')", name="ck_background_jobs_status"),
        CheckConstraint("attempt >= 0 AND max_attempts > 0", name="ck_background_jobs_attempts"),
        CheckConstraint("payload_version > 0 AND fencing_token >= 0", name="ck_background_jobs_versions"),
        Index("ix_background_jobs_due", "status", "run_after", "priority"),
        Index("ix_background_jobs_resource", "resource_key"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_type: Mapped[str] = mapped_column("type", String(64), nullable=False)
    resource_key: Mapped[str] = mapped_column(String(256), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    payload_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    # Jobs resolve current business data by reference; credentials never belong here.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="PENDING")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    attempt_count: Mapped[int] = mapped_column("attempt", Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    lease_owner: Mapped[str | None] = mapped_column("owner", String(128))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fencing_token: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    last_error_code: Mapped[str | None] = mapped_column("error", String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BackgroundJobResourceORM(Base):
    """Never delete these rows: their fence must survive across distinct jobs."""

    __tablename__ = "background_job_resources"
    __table_args__ = (
        CheckConstraint("fencing_token >= 0", name="ck_background_job_resources_fence"),
    )

    resource_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    job_id: Mapped[str | None] = mapped_column(String(64))
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fencing_token: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
