"""Durable record of a verified full-file delivery (入库确认).

A transfer plan finishing is not the same as a file being stored: the plan only
proves that bytes moved.  A landing records where the consumer placed the
verified content, how it was verified, and whether that consumer is a storage
node, so the drive can say "stored on the NAS" from evidence instead of guessing.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

LANDING_VERIFICATIONS = ("full_hash", "chunk_hashes")
MAX_LANDING_PATH = 1024
MAX_TARGET_FOLDER = 255


class FileLandingORM(Base):
    __tablename__ = "file_landings"
    __table_args__ = (
        CheckConstraint("verification IN ('full_hash','chunk_hashes')", name="ck_file_landing_verification"),
        CheckConstraint("size_bytes >= 0", name="ck_file_landing_size"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    landing_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_node: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    verification: Mapped[str] = mapped_column(String(16), nullable=False)
    stored_path: Mapped[Optional[str]] = mapped_column(String(MAX_LANDING_PATH), nullable=True)
    library_path: Mapped[Optional[str]] = mapped_column(String(MAX_LANDING_PATH), nullable=True)
    target_folder: Mapped[Optional[str]] = mapped_column(String(MAX_TARGET_FOLDER), nullable=True)
    landed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, index=True)


class FileLandingResponse(BaseModel):
    landing_id: str
    plan_id: str
    request_id: str
    content_hash: str
    node_id: str
    storage_node: bool
    size_bytes: int
    verification: str
    stored_path: Optional[str] = None
    library_path: Optional[str] = None
    target_folder: Optional[str] = None
    landed_at: datetime

    model_config = ConfigDict(from_attributes=True)
