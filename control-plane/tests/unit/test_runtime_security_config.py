"""Non-local startup must reject forgeable or public placeholder credentials."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from pydantic import SecretStr

from app.core.config import (
    APISettings,
    DatabaseSettings,
    OIDCSettings,
    PrivilegedAccessSettings,
    RedisSettings,
    SecurityAuditSettings,
    SecurityAuditDestinationPolicyError,
    Settings,
    require_security_audit_delivery_destinations,
    validate_runtime_security,
)


def runtime_config(
    *,
    environment: str = "production",
    secret_key: str = "s" * 48,
    database_url: str = (
        "postgresql+asyncpg://control:private@db.internal/control?ssl=verify-full"
    ),
    api_keys: str = "",
    node_api_keys: str = "",
    redis_password: str | None = None,
    redis_url: str | None = None,
    oidc: OIDCSettings | None = None,
    legacy_node_registration_enabled: bool = False,
    privileged_mode: str = "independent",
) -> Settings:
    return Settings(
        _env_file=None,
        environment=environment,
        api=APISettings(
            _env_file=None,
            secret_key=secret_key,
            api_keys=api_keys,
            node_api_keys=node_api_keys,
            legacy_node_registration_enabled=legacy_node_registration_enabled,
            cors_origins=["https://console.example.test"],
        ),
        database=DatabaseSettings(_env_file=None, url=database_url),
        redis=(
            RedisSettings(_env_file=None, password=redis_password)
            if redis_url is None
            else RedisSettings(
                _env_file=None,
                url=redis_url,
                password=redis_password,
            )
        ),
        oidc=oidc or OIDCSettings(_env_file=None),
        privileged_access=PrivilegedAccessSettings(
            _env_file=None,
            mode=privileged_mode,
            owner_username="owner" if privileged_mode == "single_owner" else "",
        ),
        security_audit=SecurityAuditSettings(
            _env_file=None,
            destinations=(
                "siem:https://siem.example.test/events,"
                "worm:https://worm.example.test/entries"
            ),
            worm_required=True,
        ),
    )


class RuntimeSecurityConfigTests(unittest.TestCase):
    @staticmethod
    def agent_config(*, key: str = "", enabled: bool = False, header: str = "X-Agent-API-Key"):
        return SimpleNamespace(keys=SecretStr(key), enabled=enabled, key_header=header)

    def test_production_rejects_empty_short_and_public_session_secrets(self) -> None:
        for value in ("", "too-short", "change-me-in-production"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                validate_runtime_security(runtime_config(secret_key=value), self.agent_config())

    def test_production_rejects_placeholder_database_and_access_keys(self) -> None:
        cases = (
            {"database_url": "postgresql+asyncpg://postgres:change-me@db/control"},
            {"api_keys": "change-me-admin-key"},
            {"node_api_keys": "replace-me-node-key"},
            {"redis_password": "example-secret"},
        )
        for values in cases:
            with self.subTest(values=values), self.assertRaises(RuntimeError) as raised:
                validate_runtime_security(runtime_config(**values), self.agent_config())
            self.assertNotIn(values.get("api_keys", "not-present"), str(raised.exception))

    def test_valid_production_configuration_and_local_defaults_pass(self) -> None:
        validate_runtime_security(runtime_config(), self.agent_config())
        validate_runtime_security(
            runtime_config(
                environment="test",
                secret_key="",
                database_url="postgresql+asyncpg://postgres:change-me@db/control",
                api_keys="change-me-admin-key",
            ),
            self.agent_config(),
        )

    def test_production_database_transport_requires_async_postgresql_tls(self) -> None:
        password = "database-password-must-not-leak"
        rejected = (
            f"postgresql+asyncpg://control:{password}@db.internal/control",
            f"postgresql+asyncpg://control:{password}@db.internal/control?ssl=disable",
            f"postgresql+asyncpg://control:{password}@db.internal/control?sslmode=require",
            f"postgresql://control:{password}@db.internal/control?ssl=require",
            f"sqlite+aiosqlite:///{password}?ssl=require",
        )
        for database_url in rejected:
            with self.subTest(database_url=database_url), self.assertRaises(
                RuntimeError
            ) as raised:
                validate_runtime_security(
                    runtime_config(database_url=database_url),
                    self.agent_config(),
                )
            self.assertNotIn(password, str(raised.exception))

        for ssl_mode in ("require", "verify-ca", "verify-full"):
            with self.subTest(ssl_mode=ssl_mode):
                validate_runtime_security(
                    runtime_config(
                        database_url=(
                            "postgresql+asyncpg://control:private@db.internal/control"
                            f"?ssl={ssl_mode}"
                        )
                    ),
                    self.agent_config(),
                )

    def test_production_explicit_redis_transport_requires_verified_tls(self) -> None:
        password = "redis-password-must-not-leak"
        rejected = (
            f"redis://:{password}@redis.internal/0",
            f"rediss://:{password}@redis.internal/0?ssl_cert_reqs=none",
            f"rediss://:{password}@redis.internal/0?ssl_cert_reqs=optional",
            f"rediss://:{password}@redis.internal/0?ssl_check_hostname=false",
        )
        for redis_url in rejected:
            with self.subTest(redis_url=redis_url), self.assertRaises(
                RuntimeError
            ) as raised:
                validate_runtime_security(
                    runtime_config(redis_url=redis_url),
                    self.agent_config(),
                )
            self.assertNotIn(password, str(raised.exception))

        for redis_url in (
            "rediss://redis.internal/0",
            "rediss://redis.internal/0?ssl_cert_reqs=required",
            (
                "rediss://redis.internal/0"
                "?ssl_cert_reqs=required&ssl_check_hostname=true"
            ),
        ):
            with self.subTest(redis_url=redis_url):
                validate_runtime_security(
                    runtime_config(redis_url=redis_url),
                    self.agent_config(),
                )

    def test_local_modes_continue_to_allow_plain_dependency_transports(self) -> None:
        for environment in ("development", "dev", "local", "test", "testing"):
            with self.subTest(environment=environment):
                validate_runtime_security(
                    runtime_config(
                        environment=environment,
                        database_url="sqlite+aiosqlite:///:memory:",
                        redis_url="redis://127.0.0.1:6379/0",
                    ),
                    self.agent_config(),
                )

    def test_legacy_registration_is_only_allowed_in_independent_local_tests(self) -> None:
        for config in (
            runtime_config(legacy_node_registration_enabled=True),
            runtime_config(
                environment="test",
                legacy_node_registration_enabled=True,
                privileged_mode="single_owner",
            ),
        ):
            with self.subTest(config=config), self.assertRaises(RuntimeError):
                validate_runtime_security(config, self.agent_config())

        validate_runtime_security(
            runtime_config(
                environment="test",
                legacy_node_registration_enabled=True,
                privileged_mode="independent",
            ),
            self.agent_config(),
        )

    def test_production_rejects_credential_overlap_weak_agent_keys_and_header_reuse(self) -> None:
        shared = "shared-credential-value-123456789"
        cases = (
            (runtime_config(api_keys=shared, node_api_keys=f"node-a:{shared}"), self.agent_config()),
            (runtime_config(api_keys=shared), self.agent_config(key=shared, enabled=True)),
            (runtime_config(), self.agent_config(key="short", enabled=True)),
            (
                runtime_config(),
                self.agent_config(
                    key="agent-credential-value-123456789",
                    enabled=True,
                    header="X-API-Key",
                ),
            ),
        )
        for config, agent in cases:
            with self.subTest(agent=agent), self.assertRaises(RuntimeError):
                validate_runtime_security(config, agent)

    def test_oidc_configuration_is_validated_at_startup_even_locally(self) -> None:
        invalid = (
            OIDCSettings(
                _env_file=None,
                enabled=True,
                issuer="http://id.example.test",
                client_id="vpsaggregation",
                redirect_uri="https://control.example.test/api/auth/oidc/callback",
            ),
            OIDCSettings(
                _env_file=None,
                enabled=True,
                issuer="https://id.example.test",
                client_id="vpsaggregation",
                redirect_uri="http://control.example.test/api/auth/oidc/callback",
            ),
            OIDCSettings(
                _env_file=None,
                enabled=True,
                issuer="https://id.example.test",
                client_id="vpsaggregation",
                redirect_uri="https://control.example.test/api/auth/oidc/callback",
                scopes="profile email",
            ),
        )
        for oidc in invalid:
            with self.subTest(oidc=oidc), self.assertRaises(RuntimeError):
                validate_runtime_security(
                    runtime_config(environment="test", oidc=oidc),
                    self.agent_config(),
                )

        valid = OIDCSettings(
            _env_file=None,
            enabled=True,
            issuer="https://id.example.test",
            client_id="vpsaggregation",
            redirect_uri="https://control.example.test/api/auth/oidc/callback",
        )
        validate_runtime_security(runtime_config(oidc=valid), self.agent_config())

    def test_audit_dispatch_destinations_and_lease_are_validated(self) -> None:
        invalid_destination = runtime_config()
        invalid_destination.security_audit.destinations = (
            "siem:http://siem.example.test/events,"
            "worm:https://worm.example.test/entries"
        )
        with self.assertRaises(RuntimeError):
            validate_runtime_security(invalid_destination, self.agent_config())

        missing_worm_credentials = runtime_config()
        missing_worm_credentials.security_audit.destinations = (
            "siem:https://siem.example.test/events,worm:s3://audit-bucket/entries"
        )
        with self.assertRaises(RuntimeError) as raised:
            validate_runtime_security(missing_worm_credentials, self.agent_config())
        self.assertNotIn("secret", str(raised.exception).lower().replace("secret_access", ""))

        invalid_lease = runtime_config()
        invalid_lease.security_audit.delivery_lease_seconds = 15
        invalid_lease.security_audit.delivery_timeout_seconds = 15
        with self.assertRaises(RuntimeError):
            validate_runtime_security(invalid_lease, self.agent_config())

    def test_mutation_audit_destinations_fail_closed_outside_local_mode(self) -> None:
        missing = runtime_config()
        missing.security_audit.destinations = ""
        with self.assertRaises(SecurityAuditDestinationPolicyError):
            require_security_audit_delivery_destinations((), config=missing)

        configured = runtime_config()
        with self.assertRaises(SecurityAuditDestinationPolicyError):
            require_security_audit_delivery_destinations(
                ("siem:https://siem.example.test/events",),
                config=configured,
            )

        destinations = tuple(configured.security_audit.destinations.split(","))
        self.assertEqual(
            require_security_audit_delivery_destinations(
                destinations,
                config=configured,
            ),
            tuple(sorted(destinations)),
        )

    def test_local_chain_compatibility_still_honors_explicit_worm_policy(self) -> None:
        local = runtime_config(environment="test")
        local.security_audit.destinations = ""
        local.security_audit.worm_required = False
        self.assertEqual(
            require_security_audit_delivery_destinations((), config=local),
            (),
        )

        local.security_audit.destinations = (
            "worm:https://worm.example.test/entries"
        )
        local.security_audit.worm_required = True
        with self.assertRaises(SecurityAuditDestinationPolicyError):
            require_security_audit_delivery_destinations((), config=local)


if __name__ == "__main__":
    unittest.main()
