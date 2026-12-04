"""Persistent single-administrator account and simplified auth schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AdminAccountORM(Base):
    """Compatible with the existing ``admin_accounts`` PostgreSQL table."""

    __tablename__ = "admin_accounts"
    __table_args__ = (
        CheckConstraint(
            "failed_login_count >= 0", name="ck_admin_accounts_failed_login_nonnegative"
        ),
        CheckConstraint(
            "auth_version > 0", name="ck_admin_accounts_auth_version_positive"
        ),
        Index("ix_admin_accounts_locked_until", "locked_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="platform_admin")
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    external_subject: Mapped[Optional[str]] = mapped_column(
        String(255), unique=True, nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_login_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    password_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    auth_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )


def _reject_control_chars(value: str, field_name: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field_name} must not contain control characters")
    return value


def _normalize_username(value: str) -> str:
    cleaned = _reject_control_chars(value.strip(), "Username")
    if len(cleaned) < 3 or len(cleaned) > 64:
        raise ValueError("Username must be between 3 and 64 characters")
    if not cleaned[0].isalnum() or any(
        not (ch.isalnum() or ch in "._-") for ch in cleaned
    ):
        raise ValueError("Username may only contain letters, digits, '.', '_' and '-'")
    return cleaned


class AdminInitializeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=3, max_length=64)
    password: SecretStr = Field(..., min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        return _normalize_username(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: SecretStr) -> SecretStr:
        _reject_control_chars(value.get_secret_value(), "Password")
        return value


class AdminLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=1, max_length=64)
    password: SecretStr = Field(..., min_length=1, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        cleaned = _reject_control_chars(value.strip(), "Username")
        if not cleaned:
            raise ValueError("Username must not be blank")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: SecretStr) -> SecretStr:
        _reject_control_chars(value.get_secret_value(), "Password")
        return value


class AdminPasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(..., min_length=1, max_length=128)
    new_password: SecretStr = Field(..., min_length=8, max_length=128)

    @field_validator("current_password", "new_password")
    @classmethod
    def validate_passwords(cls, value: SecretStr) -> SecretStr:
        _reject_control_chars(value.get_secret_value(), "Password")
        return value


class AdminAuthStatusResponse(BaseModel):
    initialized: bool
    username: Optional[str] = None
    password_login_enabled: bool = True


class AdminTokenResponse(BaseModel):
    authenticated: bool = True
    token_type: str = "bearer"
    access_token: Optional[str] = None
    username: str
    role: str = "platform_admin"
    session_id: str
    issued_at: datetime
    expires_at: datetime
    expires_in: int


class AdminSessionResponse(BaseModel):
    authenticated: bool = True
    username: str
    role: str = "platform_admin"
    auth_method: str
    session_id: Optional[str] = None
    issued_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None


class AdminPasswordChangeResponse(BaseModel):
    changed: bool = True
    username: str
    password_changed_at: datetime
