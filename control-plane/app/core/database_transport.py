"""Build SQLAlchemy/asyncpg connections without leaking TLS URL options.

SQLAlchemy parses URL query parameters before calling ``asyncpg.connect``.
libpq-style options such as ``sslrootcert`` are therefore passed as unexpected
keyword arguments unless the application converts them to an ``SSLContext``.
Keep that conversion in one place so the API, Alembic and maintenance scripts
enforce identical certificate and hostname rules.
"""
from __future__ import annotations

import ssl
from typing import Any

from sqlalchemy.engine import URL, make_url


_TLS_QUERY_KEYS = frozenset({"ssl", "sslrootcert", "sslcert", "sslkey"})
_TLS_MODES = frozenset({"require", "verify-ca", "verify-full"})


def _query_scalar(url: URL, name: str) -> str | None:
    value = url.query.get(name)
    if value is None:
        return None
    if isinstance(value, tuple):
        if len(value) != 1:
            raise ValueError(f"database TLS option {name} must appear exactly once")
        value = value[0]
    result = str(value).strip()
    if not result:
        raise ValueError(f"database TLS option {name} may not be empty")
    return result


def asyncpg_engine_configuration(
    raw_url: str | URL,
) -> tuple[URL, dict[str, Any]]:
    """Return a sanitized URL and verified asyncpg connection arguments.

    ``require`` provides encryption without identity verification for isolated
    compatibility labs. Production should use ``verify-full``. The caller's
    runtime policy decides which modes are acceptable; this function preserves
    the exact asyncpg semantics and removes driver-incompatible URL options.
    """

    url = make_url(raw_url)
    if url.drivername != "postgresql+asyncpg":
        return url, {}

    mode = _query_scalar(url, "ssl")
    root_cert = _query_scalar(url, "sslrootcert")
    client_cert = _query_scalar(url, "sslcert")
    client_key = _query_scalar(url, "sslkey")

    if mode is None:
        if root_cert or client_cert or client_key:
            raise ValueError("database TLS files require an explicit ssl mode")
        return url, {}
    if mode not in _TLS_MODES:
        raise ValueError("database ssl mode must be require, verify-ca, or verify-full")
    if bool(client_cert) != bool(client_key):
        raise ValueError("database sslcert and sslkey must be configured together")
    if mode == "require" and root_cert:
        raise ValueError("database sslrootcert requires verify-ca or verify-full")

    if mode == "require":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    else:
        context = ssl.create_default_context(
            purpose=ssl.Purpose.SERVER_AUTH,
            cafile=root_cert,
        )
        context.check_hostname = mode == "verify-full"
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if client_cert and client_key:
        context.load_cert_chain(certfile=client_cert, keyfile=client_key)

    sanitized = url.difference_update_query(_TLS_QUERY_KEYS)
    return sanitized, {"connect_args": {"ssl": context}}

