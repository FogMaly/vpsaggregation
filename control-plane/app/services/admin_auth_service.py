"""Hardened single-admin authentication service with anti-enumeration and progressive lockout."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_passwords import (
    dummy_password_hash,
    hash_password,
    verify_password,
    verify_password_with_upgrade,
)
from app.core.auth import create_jwt_token
from app.core.config import settings
from app.models.admin import (
    AdminAccountORM,
    AdminAuthStatusResponse,
    AdminInitializeRequest,
    AdminLoginRequest,
    AdminPasswordChangeRequest,
    AdminPasswordChangeResponse,
    AdminTokenResponse,
)

MAX_ACCOUNT_LOCKOUT_SECONDS = 3600


class AdminAuthError(Exception):
    """Base error for admin auth operations."""


class AdminAlreadyInitializedError(AdminAuthError):
    pass


class AdminLoginError(AdminAuthError):
    pass


class AdminPasswordChangeError(AdminAuthError):
    pass


class AdminAuthService:
    """Single-admin username/password auth backed by ``admin_accounts``."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _first_account(self) -> AdminAccountORM | None:
        return (
            await self.session.execute(
                select(AdminAccountORM).order_by(AdminAccountORM.id.asc()).limit(1)
            )
        ).scalar_one_or_none()

    async def _account_by_username(self, username: str) -> AdminAccountORM | None:
        return (
            await self.session.execute(
                select(AdminAccountORM).where(AdminAccountORM.username == username)
            )
        ).scalar_one_or_none()

    async def get_status(self) -> AdminAuthStatusResponse:
        """Return initialization status without disclosing the administrator username."""
        account = await self._first_account()
        return AdminAuthStatusResponse(
            initialized=account is not None,
            username=None,
            password_login_enabled=True,
        )

    async def initialize_admin(self, payload: AdminInitializeRequest) -> AdminTokenResponse:
        existing = await self._first_account()
        if existing is not None:
            raise AdminAlreadyInitializedError("Administrator account is already initialized")

        now = datetime.utcnow()
        password_hash = await anyio.to_thread.run_sync(
            hash_password, payload.password.get_secret_value()
        )
        account = AdminAccountORM(
            username=payload.username,
            password_hash=password_hash,
            is_active=True,
            role="platform_admin",
            mfa_enabled=False,
            created_at=now,
            updated_at=now,
            last_login_at=now,
            password_changed_at=now,
            auth_version=1,
        )
        self.session.add(account)
        await self.session.flush()
        return self._issue_token(account)

    async def login(self, payload: AdminLoginRequest) -> AdminTokenResponse:
        account = await self._account_by_username(payload.username)
        raw_password = payload.password.get_secret_value()
        if account is None or not account.is_active:
            await anyio.to_thread.run_sync(verify_password, raw_password, dummy_password_hash())
            raise AdminLoginError("Invalid username or password")

        now = datetime.utcnow()
        window_seconds = max(settings.api.login_failure_window_seconds, 1)
        limit = max(settings.api.login_failure_limit, 1)

        if account.locked_until and account.locked_until > now:
            # Constant-time dummy verify + uniform error to prevent username/lockout enumeration
            await anyio.to_thread.run_sync(verify_password, raw_password, dummy_password_hash())
            raise AdminLoginError("Invalid username or password")

        # Reset stale failure window only when a prior lockout has expired by more than
        # `window_seconds` (decay window), or when no lockout is recorded and the failure
        # window itself has expired. Preserving `failed_login_count` immediately after
        # lockout expiry ensures repeated brute-force retries trigger exponential backoff.
        if account.locked_until is not None and account.locked_until <= now:
            expired_for = (now - account.locked_until).total_seconds()
            account.locked_until = None
            if expired_for > window_seconds:
                account.failed_login_count = 0
                account.failed_login_started_at = None
            else:
                account.failed_login_started_at = now
        elif (
            account.locked_until is None
            and account.failed_login_started_at is not None
            and (now - account.failed_login_started_at).total_seconds() > window_seconds
        ):
            account.failed_login_count = 0
            account.failed_login_started_at = None

        verified, upgraded_hash = await anyio.to_thread.run_sync(
            verify_password_with_upgrade, raw_password, account.password_hash
        )
        if not verified:
            account.failed_login_count = int(account.failed_login_count or 0) + 1
            if account.failed_login_started_at is None:
                account.failed_login_started_at = now
            if account.failed_login_count >= limit:
                overflow_steps = min(account.failed_login_count - limit, 4)
                lock_duration = min(
                    window_seconds * (2 ** overflow_steps),
                    MAX_ACCOUNT_LOCKOUT_SECONDS,
                )
                account.locked_until = now + timedelta(seconds=lock_duration)
            # Commit failed-login state before raising so FastAPI's get_db() exception
            # handler never rolls back `failed_login_count` / `locked_until`.
            await self.session.commit()
            raise AdminLoginError("Invalid username or password")

        if upgraded_hash:
            account.password_hash = upgraded_hash
        account.failed_login_count = 0
        account.failed_login_started_at = None
        account.locked_until = None
        account.last_login_at = now
        await self.session.flush()
        return self._issue_token(account)

    async def change_password(
        self,
        *,
        account_id: int | None,
        username: str | None,
        payload: AdminPasswordChangeRequest,
    ) -> AdminPasswordChangeResponse:
        account = None
        if account_id is not None:
            account = (
                await self.session.execute(
                    select(AdminAccountORM).where(AdminAccountORM.id == account_id)
                )
            ).scalar_one_or_none()
        if account is None and username:
            account = await self._account_by_username(username)
        if account is None:
            account = await self._first_account()
        if account is None:
            raise AdminPasswordChangeError("Administrator account not found")

        current_raw = payload.current_password.get_secret_value()
        new_raw = payload.new_password.get_secret_value()
        current_ok = await anyio.to_thread.run_sync(
            verify_password, current_raw, account.password_hash
        )
        if not current_ok:
            raise AdminPasswordChangeError("Current password is incorrect")
        if current_raw == new_raw:
            raise AdminPasswordChangeError("New password must differ from current password")

        now = datetime.utcnow()
        account.password_hash = await anyio.to_thread.run_sync(hash_password, new_raw)
        account.password_changed_at = now
        account.updated_at = now
        account.auth_version = int(account.auth_version or 1) + 1
        await self.session.flush()
        return AdminPasswordChangeResponse(
            changed=True,
            username=account.username,
            password_changed_at=now.replace(tzinfo=timezone.utc),
        )

    @staticmethod
    def _issue_token(account: AdminAccountORM) -> AdminTokenResponse:
        token, jwt_payload = create_jwt_token(
            account.username,
            account_id=account.id,
            auth_version=int(account.auth_version or 1),
        )
        expires_in = max(
            1, int((jwt_payload.exp - jwt_payload.iat).total_seconds())
        )
        return AdminTokenResponse(
            authenticated=True,
            token_type="bearer",
            access_token=token,
            username=account.username,
            role="platform_admin",
            session_id=jwt_payload.jti or "",
            issued_at=jwt_payload.iat,
            expires_at=jwt_payload.exp,
            expires_in=expires_in,
        )
