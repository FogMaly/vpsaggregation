from __future__ import annotations

import unittest
from datetime import datetime

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import create_app
from app.api.routes.auth import _login_failure_limiter, get_admin_auth_service
from app.core.config import settings
from app.core.admin_mfa import AdminMFASecretCipher, totp_code
from app.core.db import Base, get_db
from app.models.admin import AdminAccountORM, AdminTOTPCredentialORM
from app.services.admin_auth_service import AdminAuthService, hash_password, verify_password


class AdminPasswordTests(unittest.TestCase):
    def test_scrypt_password_hash_round_trip_and_malformed_input(self) -> None:
        encoded = hash_password("correct horse battery staple", salt=b"1" * 16)
        self.assertTrue(verify_password("correct horse battery staple", encoded))
        self.assertFalse(verify_password("wrong password", encoded))
        self.assertFalse(verify_password("anything", "not-a-password-hash"))
        self.assertNotIn("correct horse battery staple", encoded)


class AdminLoginFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_api_keys = settings.api.api_keys
        self.original_secret_key = settings.api.secret_key
        self.original_session_hours = settings.api.session_hours
        self.original_login_failure_limit = settings.api.login_failure_limit
        self.original_oidc_enabled = settings.oidc.enabled
        settings.api.api_keys = "bootstrap-test-key"
        settings.api.secret_key = "test-secret-key-that-is-long-enough-for-jwt"
        settings.api.session_hours = 12
        settings.api.login_failure_limit = 10
        settings.oidc.enabled = False
        _login_failure_limiter._failures.clear()

        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.app = create_app()

        async def service_override():
            async with self.sessions() as session:
                service = AdminAuthService(session)
                try:
                    yield service
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        self.app.dependency_overrides[get_admin_auth_service] = service_override

        async def database_override():
            async with self.sessions() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        self.app.dependency_overrides[get_db] = database_override
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()
        settings.api.api_keys = self.original_api_keys
        settings.api.secret_key = self.original_secret_key
        settings.api.session_hours = self.original_session_hours
        settings.api.login_failure_limit = self.original_login_failure_limit
        settings.oidc.enabled = self.original_oidc_enabled
        _login_failure_limiter._failures.clear()

    async def test_first_run_initialize_login_and_bearer_session(self) -> None:
        status = await self.client.get("/api/auth/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(
            status.json(),
            {
                "initialized": False,
                "bootstrap_required": True,
                "bootstrap_available": True,
                "oidc_available": False,
                "webauthn_available": False,
            },
        )

        invalid_bootstrap = await self.client.post(
            "/api/auth/initialize",
            json={
                "username": "admin",
                "password": "long-enough-password",
                "bootstrap_key": "wrong",
            },
        )
        self.assertEqual(invalid_bootstrap.status_code, 401)

        initialized = await self.client.post(
            "/api/auth/initialize",
            json={
                "username": "Admin",
                "password": "long-enough-password",
                "bootstrap_key": "bootstrap-test-key",
                "external_subject": "oidc|first-admin",
            },
        )
        self.assertEqual(initialized.status_code, 201)
        initialized_payload = initialized.json()
        self.assertEqual(initialized_payload["username"], "admin")
        self.assertEqual(initialized_payload["token_type"], "bearer")
        self.assertEqual(
            initialized_payload["expires_in"],
            settings.api.access_token_minutes * 60,
        )
        self.assertEqual(initialized.headers["cache-control"], "no-store")
        self.assertEqual(initialized.headers["pragma"], "no-cache")
        async with self.sessions() as session:
            account = await session.get(AdminAccountORM, 1)
            self.assertEqual(account.external_subject, "oidc|first-admin")

        repeated = await self.client.post(
            "/api/auth/initialize",
            json={
                "username": "other",
                "password": "another-long-password",
                "bootstrap_key": "bootstrap-test-key",
            },
        )
        self.assertEqual(repeated.status_code, 409)

        wrong_login = await self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong"},
        )
        self.assertEqual(wrong_login.status_code, 401)
        self.assertEqual(wrong_login.json()["detail"], "Invalid username or password")

        logged_in = await self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "long-enough-password"},
        )
        self.assertEqual(logged_in.status_code, 200)
        token = logged_in.json()["access_token"]
        self.assertEqual(logged_in.headers["cache-control"], "no-store")

        anonymous_session = await self.client.get("/api/auth/session")
        self.assertEqual(anonymous_session.status_code, 401)
        authenticated_session = await self.client.get(
            "/api/auth/session",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(authenticated_session.status_code, 200)
        session_payload = authenticated_session.json()
        self.assertTrue(session_payload["authenticated"])
        self.assertEqual(session_payload["username"], "admin")
        self.assertEqual(session_payload["role"], "platform_admin")
        self.assertIn("admin:write", session_payload["permissions"])
        self.assertFalse(session_payload["mfa"])
        self.assertFalse(session_payload["step_up"])

        final_status = await self.client.get("/api/auth/status")
        self.assertTrue(final_status.json()["initialized"])

    async def test_login_rate_limit_runs_before_repeated_scrypt_work(self) -> None:
        async with self.sessions() as session:
            session.add(
                AdminAccountORM(
                    id=1,
                    username="admin",
                    password_hash=hash_password("correct-password"),
                    is_active=True,
                )
            )
            await session.commit()
        settings.api.login_failure_limit = 2
        for _ in range(2):
            failed = await self.client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "wrong-password"},
            )
            self.assertEqual(failed.status_code, 401)

        blocked = await self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "correct-password"},
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.headers["cache-control"], "no-store")

    async def test_cookie_mode_hides_bearer_enforces_origin_and_revokes(self) -> None:
        async with self.sessions() as session:
            session.add(
                AdminAccountORM(
                    id=1,
                    username="owner",
                    password_hash=hash_password("correct-password"),
                    is_active=True,
                )
            )
            await session.commit()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="https://control.test",
        ) as browser:
            logged_in = await browser.post(
                "/api/auth/login/password",
                headers={"X-VPSAgg-Session-Mode": "cookie"},
                json={"username": "owner", "password": "correct-password"},
            )
            self.assertEqual(logged_in.status_code, 200, logged_in.text)
            session_result = logged_in.json()["session"]
            self.assertEqual(session_result["access_token"], "")
            cookie = logged_in.headers["set-cookie"].lower()
            self.assertIn("__host-vpsagg_admin_session=", cookie)
            self.assertIn("httponly", cookie)
            self.assertIn("secure", cookie)
            self.assertIn("samesite=strict", cookie)
            self.assertIn("path=/", cookie)

            current = await browser.get("/api/auth/session")
            self.assertEqual(current.status_code, 200, current.text)
            self.assertEqual(current.json()["username"], "owner")

            ambiguous = await browser.get(
                "/api/auth/session",
                headers={"Authorization": "Bearer a-different-session"},
            )
            self.assertEqual(ambiguous.status_code, 401, ambiguous.text)

            no_origin = await browser.post("/api/auth/logout")
            self.assertEqual(no_origin.status_code, 403, no_origin.text)
            self.assertEqual(no_origin.json()["detail"], "Browser session origin denied")

            logged_out = await browser.post(
                "/api/auth/logout",
                headers={"Origin": "https://control.test"},
            )
            self.assertEqual(logged_out.status_code, 204, logged_out.text)
            self.assertIn("max-age=0", logged_out.headers["set-cookie"].lower())
            self.assertEqual((await browser.get("/api/auth/session")).status_code, 401)

    async def test_password_login_uses_one_time_mfa_challenge_before_session(self) -> None:
        secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        version, ciphertext = AdminMFASecretCipher().encrypt(secret)
        async with self.sessions() as session:
            session.add(
                AdminAccountORM(
                    id=1,
                    username="owner",
                    password_hash=hash_password("correct-password"),
                    is_active=True,
                    role="platform_admin",
                    mfa_enabled=True,
                )
            )
            session.add(
                AdminTOTPCredentialORM(
                    account_id=1,
                    secret_ciphertext=ciphertext,
                    key_version=version,
                    confirmed_at=datetime.utcnow(),
                    updated_at=datetime.utcnow(),
                )
            )
            await session.commit()

        started = await self.client.post(
            "/api/auth/login/password",
            json={"username": "owner", "password": "correct-password"},
        )
        self.assertEqual(started.status_code, 200)
        started_payload = started.json()
        self.assertTrue(started_payload["mfa_required"])
        self.assertIsNone(started_payload["session"])
        self.assertGreater(len(started_payload["challenge_token"]), 32)
        self.assertNotIn("access_token", started_payload)

        wrong = await self.client.post(
            "/api/auth/login/mfa",
            json={
                "challenge_token": started_payload["challenge_token"],
                "totp_code": "000000",
            },
        )
        self.assertEqual(wrong.status_code, 401)

        completed = await self.client.post(
            "/api/auth/login/mfa",
            json={
                "challenge_token": started_payload["challenge_token"],
                "totp_code": totp_code(secret, datetime.utcnow()),
            },
        )
        self.assertEqual(completed.status_code, 200)
        self.assertTrue(completed.json()["mfa"])

        replay = await self.client.post(
            "/api/auth/login/mfa",
            json={
                "challenge_token": started_payload["challenge_token"],
                "totp_code": totp_code(secret, datetime.utcnow()),
            },
        )
        self.assertEqual(replay.status_code, 401)

        session_response = await self.client.get(
            "/api/auth/session",
            headers={"Authorization": f"Bearer {completed.json()['access_token']}"},
        )
        self.assertEqual(session_response.status_code, 200)
        self.assertEqual(session_response.json()["auth_method"], "password_totp")
        self.assertIsNotNone(session_response.json()["expires_at"])


if __name__ == "__main__":
    unittest.main()
