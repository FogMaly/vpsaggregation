"""Comprehensive security & hardening tests for macOS lock-screen auth launch."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import _origin_matches_request, create_app
from app.api.routes.auth import _login_limiter
from app.core.admin_login_rate_limit import AdminLoginRateLimiter
from app.core.admin_passwords import hash_password
from app.core.cache import CacheClient
from app.core.config import settings
from app.core.db import Base, get_db
from app.core.token_revocation import clear_local_revocations
from app.models.admin import AdminAccountORM


class MacOSLockScreenAuthHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_env = settings.environment
        self.original_debug = settings.debug
        self.original_secret = settings.api.secret_key
        self.original_limit = settings.api.login_failure_limit
        self.original_window = settings.api.login_failure_window_seconds
        self.original_cors = list(settings.api.cors_origins)
        self.original_proxy = settings.api.proxy_headers

        settings.environment = "test"
        settings.debug = False
        settings.api.secret_key = "test-hardened-secret-key-at-least-32-bytes"
        settings.api.login_failure_limit = 3
        settings.api.login_failure_window_seconds = 120
        settings.api.cors_origins = ["*"]
        settings.api.proxy_headers = True

        _login_limiter._failures.clear()
        await clear_local_revocations()

        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as session:
            session.add(
                AdminAccountORM(
                    username="secretadmin",
                    password_hash=hash_password("SuperStrong#Pass99"),
                    is_active=True,
                    role="platform_admin",
                    auth_version=1,
                )
            )
            await session.commit()

        self.app = create_app()

        async def db_override():
            async with self.sessions() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        self.app.dependency_overrides[get_db] = db_override
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="https://vps.fogidc.com",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()
        settings.environment = self.original_env
        settings.debug = self.original_debug
        settings.api.secret_key = self.original_secret
        settings.api.login_failure_limit = self.original_limit
        settings.api.login_failure_window_seconds = self.original_window
        settings.api.cors_origins = self.original_cors
        settings.api.proxy_headers = self.original_proxy
        _login_limiter._failures.clear()
        await clear_local_revocations()

    async def test_status_never_discloses_admin_username_and_sets_security_headers(self) -> None:
        resp = await self.client.get("/api/auth/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["initialized"])
        self.assertIsNone(body["username"])
        self.assertNotIn("secretadmin", resp.text)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")
        self.assertEqual(resp.headers.get("pragma"), "no-cache")
        self.assertEqual(resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(resp.headers.get("x-frame-options"), "DENY")
        self.assertEqual(resp.headers.get("referrer-policy"), "no-referrer")

    async def test_anti_enumeration_uniform_error_for_unknown_wrong_and_locked(self) -> None:
        r_unknown = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.1"},
            json={"username": "nonexistent", "password": "WrongPassword1"},
        )
        r_wrong = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.2"},
            json={"username": "secretadmin", "password": "WrongPassword1"},
        )
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            acct.locked_until = datetime.utcnow() + timedelta(minutes=10)
            await session.commit()

        r_locked = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.3"},
            json={"username": "secretadmin", "password": "SuperStrong#Pass99"},
        )

        self.assertEqual(r_unknown.status_code, 401)
        self.assertEqual(r_wrong.status_code, 401)
        self.assertEqual(r_locked.status_code, 401)
        self.assertEqual(r_unknown.json()["detail"], r_wrong.json()["detail"])
        self.assertEqual(r_wrong.json()["detail"], r_locked.json()["detail"])

    async def test_ip_rate_limit_blocks_username_spraying_and_spoofed_xff(self) -> None:
        # Attacker rotates usernames and spoofs leftmost X-Forwarded-For, while Nginx sets rightmost real IP
        for idx in range(3):
            r = await self.client.post(
                "/api/auth/login",
                headers={"X-Forwarded-For": f"203.0.113.{idx + 1}, 198.51.100.77"},
                json={"username": f"guess_{idx}", "password": "bad-password"},
            )
            self.assertEqual(r.status_code, 401)

        blocked = await self.client.post(
            "/api/auth/login",
            headers={"X-Forwarded-For": "203.0.113.99, 198.51.100.77"},
            json={"username": "secretadmin", "password": "SuperStrong#Pass99"},
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("retry-after", blocked.headers)
        self.assertGreaterEqual(int(blocked.headers["retry-after"]), 1)

    async def test_injection_and_control_char_payloads_rejected_cleanly(self) -> None:
        # Control chars / NUL / CRLF rejected at schema validation layer (422)
        for bad_payload in (
            {"username": "admin\x00", "password": "password123"},
            {"username": "admin\r\nX-Injected: 1", "password": "password123"},
            {"username": "secretadmin", "password": "abc\x00def"},
            {"username": "secretadmin", "password": "abc", "role": "superadmin"},
        ):
            r = await self.client.post(
                "/api/auth/login",
                headers={"X-Real-IP": "198.51.100.50"},
                json=bad_payload,
            )
            self.assertEqual(r.status_code, 422, f"Expected 422 for {bad_payload}")

        # SQLi strings never bypass auth or throw 500
        for sqli_user in ("' OR '1'='1", "secretadmin' --", "'; DROP TABLE admin_accounts; --"):
            r = await self.client.post(
                "/api/auth/login",
                headers={"X-Real-IP": f"198.51.100.{60 + len(sqli_user)}"},
                json={"username": sqli_user, "password": "' OR '1'='1"},
            )
            self.assertEqual(r.status_code, 401)

    async def test_cookie_samesite_strict_csrf_guard_and_server_side_logout_revocation(self) -> None:
        login = await self.client.post(
            "/api/auth/login",
            headers={"Origin": "https://vps.fogidc.com"},
            json={"username": "secretadmin", "password": "SuperStrong#Pass99"},
        )
        self.assertEqual(login.status_code, 200)
        cookie_hdr = login.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", cookie_hdr)
        self.assertIn("secure", cookie_hdr)
        self.assertIn("samesite=strict", cookie_hdr)
        token = login.json()["access_token"]

        # Valid session works
        sess = await self.client.get("/api/auth/session")
        self.assertEqual(sess.status_code, 200)
        self.assertEqual(sess.json()["username"], "secretadmin")

        # Cross-site POST with admin cookie blocked by CSRF Origin / Sec-Fetch-Site guard
        csrf_origin = await self.client.post(
            "/api/auth/logout",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(csrf_origin.status_code, 403)

        csrf_fetch = await self.client.post(
            "/api/auth/logout",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(csrf_fetch.status_code, 403)

        # Same-origin logout succeeds and revokes JWT server-side
        logout = await self.client.post(
            "/api/auth/logout",
            headers={"Origin": "https://vps.fogidc.com"},
        )
        self.assertEqual(logout.status_code, 200)

        # Replaying previously issued Bearer token MUST fail with 401 after logout
        replay = await self.client.get(
            "/api/auth/session",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(replay.status_code, 401)

    async def test_wildcard_cors_never_reflects_credentials_and_prod_hides_docs(self) -> None:
        cors_resp = await self.client.options(
            "/api/auth/login",
            headers={
                "Origin": "https://attacker.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        self.assertNotEqual(
            cors_resp.headers.get("access-control-allow-credentials", "").lower(),
            "true",
        )

        # Production app must hide /docs and /openapi.json
        settings.environment = "production"
        settings.debug = False
        prod_app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=prod_app),
            base_url="https://vps.fogidc.com",
        ) as prod_client:
            self.assertEqual((await prod_client.get("/docs")).status_code, 404)
            self.assertEqual((await prod_client.get("/openapi.json")).status_code, 404)

    async def test_redis_fail_closed_and_bounded_local_memory(self) -> None:
        limiter = AdminLoginRateLimiter(max_local_keys=64)
        for i in range(100):
            await limiter.fail(f"ip:10.0.0.{i}")
        self.assertLessEqual(len(limiter._failures), 64)

        with (
            patch.object(AdminLoginRateLimiter, "_redis_enabled", return_value=True),
            patch.object(
                CacheClient,
                "get_client",
                AsyncMock(side_effect=ConnectionError("redis down")),
            ),
        ):
            self.assertTrue(await limiter.blocked("ip:203.0.113.5"))

    async def test_db_lockout_persists_across_401s_and_exponentially_backs_off(self) -> None:
        # 1st and 2nd failed logins from distinct IPs must persist in DB (not rolled back on 401)
        for idx, ip in enumerate(("198.51.100.10", "198.51.100.11"), start=1):
            resp = await self.client.post(
                "/api/auth/login",
                headers={"X-Real-IP": ip},
                json={"username": "secretadmin", "password": "WrongPassword!"},
            )
            self.assertEqual(resp.status_code, 401)
            async with self.sessions() as session:
                acct = await session.get(AdminAccountORM, 1)
                self.assertEqual(acct.failed_login_count, idx)
                self.assertIsNotNone(acct.failed_login_started_at)
                self.assertIsNone(acct.locked_until)

        # 3rd failed login (limit=3) triggers initial lockout (~window_seconds = 120s)
        before_lock1 = datetime.utcnow()
        resp3 = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.12"},
            json={"username": "secretadmin", "password": "WrongPassword!"},
        )
        self.assertEqual(resp3.status_code, 401)
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            self.assertEqual(acct.failed_login_count, 3)
            self.assertIsNotNone(acct.locked_until)
            lock1_seconds = (acct.locked_until - before_lock1).total_seconds()
            self.assertGreaterEqual(lock1_seconds, 115)
            self.assertLessEqual(lock1_seconds, 130)

        # While locked, even the correct password from a new IP must fail with 401
        while_locked = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.13"},
            json={"username": "secretadmin", "password": "SuperStrong#Pass99"},
        )
        self.assertEqual(while_locked.status_code, 401)

        # Expire the 1st lockout by 1s (with failed_login_started_at older than window_seconds):
        # another failed login MUST increment count to 4 and double backoff to ~240s.
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            acct.failed_login_started_at = datetime.utcnow() - timedelta(seconds=200)
            acct.locked_until = datetime.utcnow() - timedelta(seconds=1)
            await session.commit()

        before_lock2 = datetime.utcnow()
        resp4 = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.14"},
            json={"username": "secretadmin", "password": "WrongPassword!"},
        )
        self.assertEqual(resp4.status_code, 401)
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            self.assertEqual(acct.failed_login_count, 4)
            self.assertIsNotNone(acct.locked_until)
            lock2_seconds = (acct.locked_until - before_lock2).total_seconds()
            self.assertGreaterEqual(lock2_seconds, 235)
            self.assertLessEqual(lock2_seconds, 250)
            self.assertGreater(lock2_seconds, lock1_seconds)

        # Expire the 2nd lockout by 1s -> 5th failed login quadruples backoff to ~480s
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            acct.locked_until = datetime.utcnow() - timedelta(seconds=1)
            await session.commit()

        before_lock3 = datetime.utcnow()
        resp5 = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.15"},
            json={"username": "secretadmin", "password": "WrongPassword!"},
        )
        self.assertEqual(resp5.status_code, 401)
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            self.assertEqual(acct.failed_login_count, 5)
            self.assertIsNotNone(acct.locked_until)
            lock3_seconds = (acct.locked_until - before_lock3).total_seconds()
            self.assertGreaterEqual(lock3_seconds, 475)
            self.assertLessEqual(lock3_seconds, 490)
            self.assertGreater(lock3_seconds, lock2_seconds)

        # Once lockout has expired by > window_seconds (decay window), failure count resets
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            acct.locked_until = datetime.utcnow() - timedelta(seconds=125)
            await session.commit()

        resp6 = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.16"},
            json={"username": "secretadmin", "password": "WrongPassword!"},
        )
        self.assertEqual(resp6.status_code, 401)
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            self.assertEqual(acct.failed_login_count, 1)
            self.assertIsNone(acct.locked_until)

        # Successful login resets all lockout counters cleanly
        resp_ok = await self.client.post(
            "/api/auth/login",
            headers={"X-Real-IP": "198.51.100.17"},
            json={"username": "secretadmin", "password": "SuperStrong#Pass99"},
        )
        self.assertEqual(resp_ok.status_code, 200)
        async with self.sessions() as session:
            acct = await session.get(AdminAccountORM, 1)
            self.assertEqual(acct.failed_login_count, 0)
            self.assertIsNone(acct.failed_login_started_at)
            self.assertIsNone(acct.locked_until)

    async def test_multihop_forwarded_proto_and_default_port_origin_normalization(self) -> None:
        self.assertTrue(
            _origin_matches_request(
                "https://vps.fogidc.com",
                scheme="https, http",
                host="vps.fogidc.com:443",
                allowed_origins=[],
            )
        )
        self.assertTrue(
            _origin_matches_request(
                "https://vps.fogidc.com:443",
                scheme="HTTPS, http",
                host="vps.fogidc.com",
                allowed_origins=[],
            )
        )
        self.assertTrue(
            _origin_matches_request(
                "http://vps.fogidc.com",
                scheme="http, http",
                host="vps.fogidc.com:80",
                allowed_origins=[],
            )
        )
        self.assertTrue(
            _origin_matches_request(
                "http://vps.fogidc.com:80",
                scheme="http",
                host="vps.fogidc.com",
                allowed_origins=[],
            )
        )
        self.assertFalse(
            _origin_matches_request(
                "https://vps.fogidc.com:8443",
                scheme="https, http",
                host="vps.fogidc.com:443",
                allowed_origins=[],
            )
        )
        self.assertFalse(
            _origin_matches_request(
                "https://evil.example",
                scheme="https, http",
                host="vps.fogidc.com:443",
                allowed_origins=[],
            )
        )

        # End-to-end check over backend HTTP transport behind multi-hop TLS proxy
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://vps.fogidc.com:443",
        ) as proxied_client:
            login = await proxied_client.post(
                "/api/auth/login",
                headers={
                    "Host": "vps.fogidc.com:443",
                    "X-Forwarded-Proto": "https, http",
                    "Origin": "https://vps.fogidc.com",
                    "X-Real-IP": "198.51.100.88",
                },
                json={"username": "secretadmin", "password": "SuperStrong#Pass99"},
            )
            self.assertEqual(login.status_code, 200)
            cookie_hdr = login.headers.get("set-cookie", "")
            self.assertIn("secure", cookie_hdr.lower())
            cookie_pair = cookie_hdr.split(";", 1)[0]

            # Mismatched origin with admin cookie MUST be blocked (confirms CSRF guard ran)
            blocked = await proxied_client.post(
                "/api/auth/logout",
                headers={
                    "Host": "vps.fogidc.com:443",
                    "X-Forwarded-Proto": "https, http",
                    "Origin": "https://evil.example",
                    "Cookie": cookie_pair,
                },
            )
            self.assertEqual(blocked.status_code, 403)

            # Cookie-authenticated POST with default :443 Host and multi-hop X-Forwarded-Proto must pass CSRF check
            logout = await proxied_client.post(
                "/api/auth/logout",
                headers={
                    "Host": "vps.fogidc.com:443",
                    "X-Forwarded-Proto": "https, http",
                    "Origin": "https://vps.fogidc.com",
                    "Cookie": cookie_pair,
                },
            )
            self.assertEqual(logout.status_code, 200)


if __name__ == "__main__":
    unittest.main()
