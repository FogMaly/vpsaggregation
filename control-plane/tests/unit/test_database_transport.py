"""Database TLS URL options become one explicit, verified SSLContext."""
from __future__ import annotations

import ssl
import unittest
from unittest.mock import Mock, patch

from app.core.database_transport import asyncpg_engine_configuration


class DatabaseTransportTests(unittest.TestCase):
    def test_require_encrypts_without_ca_or_hostname_verification(self) -> None:
        url, options = asyncpg_engine_configuration(
            "postgresql+asyncpg://control:private@db.internal/control?ssl=require"
        )
        self.assertNotIn("ssl", url.query)
        context = options["connect_args"]["ssl"]
        self.assertIs(context.verify_mode, ssl.CERT_NONE)
        self.assertFalse(context.check_hostname)
        self.assertEqual(ssl.TLSVersion.TLSv1_2, context.minimum_version)

    def test_verify_full_uses_ca_hostname_and_sanitizes_driver_url(self) -> None:
        context = Mock()
        with patch(
            "app.core.database_transport.ssl.create_default_context",
            return_value=context,
        ) as create_context:
            url, options = asyncpg_engine_configuration(
                "postgresql+asyncpg://control:private@127.0.0.1/control"
                "?ssl=verify-full&sslrootcert=/run/private-ca.crt"
            )

        create_context.assert_called_once_with(
            purpose=ssl.Purpose.SERVER_AUTH,
            cafile="/run/private-ca.crt",
        )
        self.assertTrue(context.check_hostname)
        self.assertEqual(ssl.TLSVersion.TLSv1_2, context.minimum_version)
        self.assertIs(context, options["connect_args"]["ssl"])
        self.assertNotIn("ssl", url.query)
        self.assertNotIn("sslrootcert", url.query)
        self.assertEqual("private", url.password)

    def test_verify_ca_keeps_chain_validation_but_disables_hostname(self) -> None:
        context = Mock()
        with patch(
            "app.core.database_transport.ssl.create_default_context",
            return_value=context,
        ):
            _url, _options = asyncpg_engine_configuration(
                "postgresql+asyncpg://control:private@db/control?ssl=verify-ca"
            )
        self.assertFalse(context.check_hostname)

    def test_invalid_or_ambiguous_tls_options_fail_closed(self) -> None:
        rejected = (
            "postgresql+asyncpg://control:private@db/control?ssl=disable",
            (
                "postgresql+asyncpg://control:private@db/control"
                "?ssl=require&sslrootcert=/run/ca.crt"
            ),
            "postgresql+asyncpg://control:private@db/control?sslcert=/run/client.crt",
            (
                "postgresql+asyncpg://control:private@db/control"
                "?ssl=verify-full&sslcert=/run/client.crt"
            ),
        )
        for url in rejected:
            with self.subTest(url=url), self.assertRaises(ValueError):
                asyncpg_engine_configuration(url)

    def test_non_asyncpg_urls_are_not_rewritten(self) -> None:
        url, options = asyncpg_engine_configuration("sqlite+aiosqlite:///:memory:")
        self.assertEqual("sqlite+aiosqlite", url.drivername)
        self.assertEqual({}, options)


if __name__ == "__main__":
    unittest.main()
