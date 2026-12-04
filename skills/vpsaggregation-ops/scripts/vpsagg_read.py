#!/usr/bin/env python3
"""Scoped VPSAggregation control-plane client for external Agents."""

from __future__ import annotations

import argparse
import binascii
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import stat
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)


USER_AGENT = "vpsaggregation-ops-skill/1"
V1_API_PREFIX = "/api/agent/v1"
V2_API_PREFIX = "/api/agent/v2"
MAX_ERROR_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_INTENT_BYTES = 64 * 1024
MAX_CERTIFICATE_BYTES = 1024 * 1024
MAX_PRIVATE_KEY_BYTES = 1024 * 1024
MAX_CA_BUNDLE_BYTES = 4 * 1024 * 1024
MAX_TLS_PATH_BYTES = 4096
MAX_PRIVATE_KEY_PASSWORD_BYTES = 16 * 1024
V2_MTLS_MODES = ("cert-files", "service-mesh")
_SAFE_PATH_ID = r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,63}"
_TRUST_DOMAIN_RE = re.compile(
    r"^(?=.{1,64}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*$"
)
_V2_UNSUPPORTED_COMMANDS = frozenset(
    {"health", "overlay", "pools", "transfers", "ingress", "decisions", "snapshot"}
)
_V1_UNSUPPORTED_COMMANDS = frozenset({"identity", "route"})
_NETWORK_COLLECTIONS = ("identities", "links", "routes", "relays", "services", "policies")
_V1_GET_EXACT_PATHS = frozenset(
    {
        f"{V1_API_PREFIX}/health",
        f"{V1_API_PREFIX}/ready",
        f"{V1_API_PREFIX}/nodes",
        f"{V1_API_PREFIX}/overlay/health",
        f"{V1_API_PREFIX}/overlay/nodes",
        f"{V1_API_PREFIX}/resource-pools",
        f"{V1_API_PREFIX}/transfers/overview",
        f"{V1_API_PREFIX}/ingress",
        f"{V1_API_PREFIX}/decisions",
        *(f"{V1_API_PREFIX}/network/{name}" for name in _NETWORK_COLLECTIONS),
    }
)
_V2_GET_EXACT_PATHS = frozenset(
    {
        f"{V2_API_PREFIX}/identity",
        f"{V2_API_PREFIX}/nodes",
        *(f"{V2_API_PREFIX}/network/{name}" for name in _NETWORK_COLLECTIONS),
    }
)
_V1_GET_DYNAMIC_PATTERNS = (
    re.compile(rf"^{re.escape(V1_API_PREFIX)}/nodes/{_SAFE_PATH_ID}$"),
    re.compile(rf"^{re.escape(V1_API_PREFIX)}/operations/{_SAFE_PATH_ID}$"),
)
_V2_GET_DYNAMIC_PATTERNS = (
    re.compile(rf"^{re.escape(V2_API_PREFIX)}/nodes/{_SAFE_PATH_ID}$"),
    re.compile(
        rf"^{re.escape(V2_API_PREFIX)}/network/"
        rf"(?:{'|'.join(_NETWORK_COLLECTIONS)})/{_SAFE_PATH_ID}$"
    ),
    re.compile(rf"^{re.escape(V2_API_PREFIX)}/operations/{_SAFE_PATH_ID}$"),
)
NODE_STATUSES = ("draft", "healthy", "enabled", "degraded", "down", "draining", "disabled")
POOL_TYPES = ("compute", "storage", "egress", "relay", "custom")
DECISION_TYPES = ("path_selection", "failover", "manual_override")
ROUTE_STATES = ("pending", "approved", "rejected", "withdrawn")


class ClientError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class NoRedirectHandler(HTTPRedirectHandler):
    """Keep credentials bound to the configured control-plane origin."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _bounded_cli_text(value: str, *, label: str, max_length: int) -> str:
    value = value.strip()
    if not value or len(value) > max_length:
        raise argparse.ArgumentTypeError(
            f"{label} must contain 1 to {max_length} characters"
        )
    return value


def _trust_domain_arg(value: str) -> str:
    value = value.strip()
    if not _TRUST_DOMAIN_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "trust domain must be a canonical lowercase DNS name up to 64 characters"
        )
    return value


def _node_id_arg(value: str) -> str:
    value = _bounded_cli_text(value, label="node ID", max_length=64)
    if not re.fullmatch(_SAFE_PATH_ID, value):
        raise argparse.ArgumentTypeError("node ID is not a safe stable identifier")
    return value


def _operation_id_arg(value: str) -> str:
    value = _bounded_cli_text(value, label="operation ID", max_length=64)
    if not re.fullmatch(_SAFE_PATH_ID, value):
        raise argparse.ArgumentTypeError("operation ID is not a safe stable identifier")
    return value


def _region_arg(value: str) -> str:
    value = _bounded_cli_text(value, label="region", max_length=64)
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise argparse.ArgumentTypeError("region contains control characters")
    return value


def _route_id_arg(value: str) -> str:
    value = _bounded_cli_text(value, label="route ID", max_length=64)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", value):
        raise argparse.ArgumentTypeError(
            "route ID must be a stable identifier, not a CIDR prefix"
        )
    return value


def _bounded_int(value: str, *, label: str, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{label} must be an integer") from None
    if parsed < minimum or parsed > maximum:
        raise argparse.ArgumentTypeError(
            f"{label} must be between {minimum} and {maximum}"
        )
    return parsed


def _limit_type(maximum: int):
    return lambda value: _bounded_int(
        value,
        label="limit",
        minimum=1,
        maximum=maximum,
    )


def _is_loopback(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def normalize_base_url(raw: str, *, allow_http: bool) -> str:
    value = raw.strip()
    if not value:
        raise ClientError("configuration_error", "VPSAGG_CONTROL_URL is required")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ClientError("configuration_error", "control URL must be absolute HTTP(S)")
    if parsed.username is not None or parsed.password is not None:
        raise ClientError("configuration_error", "control URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ClientError("configuration_error", "control URL must not contain query or fragment")
    try:
        parsed.port
    except ValueError:
        raise ClientError("configuration_error", "control URL contains an invalid port") from None
    if parsed.scheme == "http" and not (_is_loopback(parsed.hostname) or allow_http):
        raise ClientError(
            "unsafe_transport",
            "cleartext HTTP is refused for non-loopback hosts; use HTTPS or explicitly allow HTTP",
        )
    path = parsed.path.rstrip("/")
    if any(part == ".." for part in path.split("/")):
        raise ClientError("configuration_error", "control URL path must not contain parent traversal")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, path, "", ""))


def _validated_tls_file(
    raw_path: str,
    *,
    label: str,
    maximum_bytes: int,
    required: bool,
) -> str:
    path = raw_path.strip()
    if not path:
        if required:
            raise ClientError("configuration_error", f"{label} is required")
        return ""
    try:
        encoded_path = os.fsencode(path)
    except (TypeError, UnicodeError):
        raise ClientError("configuration_error", f"{label} path is invalid") from None
    if len(encoded_path) > MAX_TLS_PATH_BYTES or b"\x00" in encoded_path:
        raise ClientError("configuration_error", f"{label} path is invalid")
    try:
        file_stat = os.stat(path)
    except OSError:
        raise ClientError("configuration_error", f"{label} cannot be read") from None
    if not stat.S_ISREG(file_stat.st_mode):
        raise ClientError("configuration_error", f"{label} must be a regular file")
    if file_stat.st_size < 1 or file_stat.st_size > maximum_bytes:
        raise ClientError(
            "configuration_error",
            f"{label} must contain 1 to {maximum_bytes} bytes",
        )
    return path


def _certificate_file_sha256(path: str) -> str:
    """Hash the first PEM leaf certificate as DER, never the PEM text."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_CERTIFICATE_BYTES + 1)
    except OSError:
        raise ClientError(
            "configuration_error", "v2 client certificate cannot be read"
        ) from None
    if len(raw) > MAX_CERTIFICATE_BYTES:
        raise ClientError(
            "configuration_error", "v2 client certificate exceeds the size limit"
        )
    begin_marker = b"-----BEGIN CERTIFICATE-----"
    end_marker = b"-----END CERTIFICATE-----"
    begin = raw.find(begin_marker)
    end = raw.find(end_marker, begin + len(begin_marker)) if begin >= 0 else -1
    if begin < 0 or end < 0:
        raise ClientError(
            "configuration_error", "v2 client certificate must contain PEM data"
        )
    end += len(end_marker)
    try:
        pem = raw[begin:end].decode("ascii")
        der = ssl.PEM_cert_to_DER_cert(pem)
    except (UnicodeDecodeError, ValueError, binascii.Error):
        raise ClientError(
            "configuration_error", "v2 client certificate contains invalid PEM data"
        ) from None
    return hashlib.sha256(der).hexdigest()


def _build_v2_ssl_context(
    *,
    mtls_mode: str,
    certificate_file: str,
    private_key_file: str,
    ca_file: str,
    expected_certificate_sha256: str,
    private_key_password: str,
) -> ssl.SSLContext:
    if mtls_mode not in V2_MTLS_MODES:
        raise ClientError(
            "configuration_error",
            "VPSAGG_AGENT_V2_MTLS_MODE must be cert-files or service-mesh",
        )

    ca_path = _validated_tls_file(
        ca_file,
        label="v2 CA bundle",
        maximum_bytes=MAX_CA_BUNDLE_BYTES,
        required=False,
    )
    try:
        context = ssl.create_default_context(
            purpose=ssl.Purpose.SERVER_AUTH,
            cafile=ca_path or None,
        )
    except (OSError, ssl.SSLError, ValueError):
        raise ClientError(
            "configuration_error", "v2 CA bundle could not initialize TLS verification"
        ) from None
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    expected = expected_certificate_sha256.strip().lower()
    if expected and not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ClientError(
            "configuration_error",
            "VPSAGG_AGENT_V2_CERT_SHA256 must be a 64-hex SHA-256 fingerprint",
        )
    if private_key_password:
        try:
            password_bytes = private_key_password.encode("utf-8")
        except UnicodeEncodeError:
            raise ClientError(
                "configuration_error", "v2 private-key password is invalid"
            ) from None
        if len(password_bytes) > MAX_PRIVATE_KEY_PASSWORD_BYTES:
            raise ClientError(
                "configuration_error", "v2 private-key password exceeds the size limit"
            )

    if mtls_mode == "service-mesh":
        if certificate_file or private_key_file or expected or private_key_password:
            raise ClientError(
                "configuration_error",
                "service-mesh mode must not configure client certificate or key settings",
            )
        return context

    certificate_path = _validated_tls_file(
        certificate_file,
        label="v2 client certificate",
        maximum_bytes=MAX_CERTIFICATE_BYTES,
        required=True,
    )
    private_key_path = _validated_tls_file(
        private_key_file,
        label="v2 client private key",
        maximum_bytes=MAX_PRIVATE_KEY_BYTES,
        required=True,
    )
    if expected and not hmac.compare_digest(
        _certificate_file_sha256(certificate_path), expected
    ):
        raise ClientError(
            "configuration_error",
            "v2 client certificate does not match VPSAGG_AGENT_V2_CERT_SHA256",
        )
    # Supplying an empty callback prevents OpenSSL from prompting interactively
    # when an encrypted key was mounted without its password.
    password: Any = private_key_password or (lambda: "")
    try:
        context.load_cert_chain(
            certfile=certificate_path,
            keyfile=private_key_path,
            password=password,
        )
    except (OSError, ssl.SSLError, ValueError):
        raise ClientError(
            "configuration_error",
            "v2 client certificate/private key could not initialize mTLS",
        ) from None
    return context


def _error_detail(body: bytes) -> str | None:
    if not body:
        return None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    if isinstance(detail, str):
        return detail[:500]
    return None


def _redact_credentials(value: Any, credentials: tuple[str, ...]) -> Any:
    credentials = tuple(credential for credential in credentials if credential)
    if not credentials:
        return value
    if isinstance(value, str):
        for credential in credentials:
            value = value.replace(credential, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [_redact_credentials(item, credentials) for item in value]
    if isinstance(value, dict):
        return {key: _redact_credentials(item, credentials) for key, item in value.items()}
    return value


def _is_allowlisted_get_path(path: str, api_version: str = "v1") -> bool:
    """Keep the reusable client constrained to the documented read surface."""
    if not isinstance(path, str) or not path or any(ord(char) < 0x20 for char in path):
        return False
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return False
    normalized = parsed.path.rstrip("/") or "/"
    exact = _V2_GET_EXACT_PATHS if api_version == "v2" else _V1_GET_EXACT_PATHS
    patterns = _V2_GET_DYNAMIC_PATTERNS if api_version == "v2" else _V1_GET_DYNAMIC_PATTERNS
    if normalized in exact:
        return True
    return any(pattern.fullmatch(normalized) for pattern in patterns)


def _preflight_command(api_version: str, command: str) -> None:
    """Reject command/version mismatches before credentials or TLS files are read."""
    if api_version not in {"v1", "v2"}:
        raise ClientError("configuration_error", "api_version must be v1 or v2")
    if api_version == "v2" and command in _V2_UNSUPPORTED_COMMANDS:
        raise ClientError(
            "unsupported_in_v2",
            f"{command} has no Agent API v2 response contract",
        )
    if api_version == "v1" and command in _V1_UNSUPPORTED_COMMANDS:
        raise ClientError(
            "unsupported_in_v1",
            f"{command} has no Agent API v1 response contract",
        )


class ScopedAgentClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float,
        allow_http: bool = False,
        agent_api_key: str = "",
        api_version: str = "v2",
        workload_token: str = "",
        mtls_mode: str = "cert-files",
        certificate_file: str = "",
        private_key_file: str = "",
        ca_file: str = "",
        expected_certificate_sha256: str = "",
        private_key_password: str = "",
    ) -> None:
        if api_version not in {"v1", "v2"}:
            raise ClientError("configuration_error", "api_version must be v1 or v2")
        normalized_mode = mtls_mode.strip().lower()
        if allow_http and not (
            api_version == "v2" and normalized_mode == "service-mesh"
        ):
            raise ClientError(
                "unsafe_transport",
                "non-loopback HTTP is allowed only for Agent API v2 service-mesh mode",
            )
        v2_material_configured = any(
            (
                workload_token,
                certificate_file,
                private_key_file,
                ca_file,
                expected_certificate_sha256,
                private_key_password,
            )
        )
        if api_version == "v1" and v2_material_configured:
            raise ClientError(
                "configuration_error",
                "explicit Agent API v1 mode must not configure v2 workload or mTLS credentials",
            )
        if api_version == "v2" and agent_api_key:
            raise ClientError(
                "configuration_error",
                "Agent API v2 mode must not configure the legacy v1 API key",
            )
        self.base_url = normalize_base_url(base_url, allow_http=allow_http)
        self.timeout = timeout
        self.agent_api_key = agent_api_key
        self.api_version = api_version
        self.workload_token = workload_token
        self.private_key_password = private_key_password
        self.ssl_context: ssl.SSLContext | None = None
        if self.api_version == "v2":
            if normalized_mode == "cert-files" and urlsplit(self.base_url).scheme != "https":
                raise ClientError(
                    "unsafe_transport",
                    "v2 cert-files mode requires an HTTPS control URL",
                )
            self.ssl_context = _build_v2_ssl_context(
                mtls_mode=normalized_mode,
                certificate_file=certificate_file,
                private_key_file=private_key_file,
                ca_file=ca_file,
                expected_certificate_sha256=expected_certificate_sha256,
                private_key_password=private_key_password,
            )

    @property
    def api_prefix(self) -> str:
        return V2_API_PREFIX if self.api_version == "v2" else V1_API_PREFIX

    @property
    def redacted_credentials(self) -> tuple[str, ...]:
        return (self.agent_api_key, self.workload_token, self.private_key_password)

    def _authentication_headers(self) -> dict[str, str]:
        if self.api_version == "v1":
            if not self.agent_api_key:
                raise ClientError(
                    "authentication_required",
                    "set VPSAGG_AGENT_API_KEY for explicit Agent API v1 access",
                )
            return {"X-Agent-API-Key": self.agent_api_key}
        if not self.workload_token:
            raise ClientError(
                "authentication_required",
                "set VPSAGG_AGENT_V2_TOKEN for Agent API v2 access",
            )
        if len(self.workload_token) > 16 * 1024 or any(
            character.isspace() or ord(character) < 0x20
            for character in self.workload_token
        ):
            raise ClientError(
                "configuration_error",
                "VPSAGG_AGENT_V2_TOKEN is not a bounded HTTP bearer token",
            )
        return {"Authorization": f"Bearer {self.workload_token}"}

    def _build_opener(self) -> Any:
        handlers: list[Any] = [ProxyHandler({}), NoRedirectHandler()]
        if self.ssl_context is not None:
            handlers.append(HTTPSHandler(context=self.ssl_context))
        return build_opener(*handlers)

    def get(self, path: str, *, query: dict[str, Any] | None = None, auth: bool = True) -> Any:
        if not _is_allowlisted_get_path(path, self.api_version):
            raise ClientError("client_error", "GET path is not allowlisted")
        suffix = f"?{urlencode(query)}" if query else ""
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if auth:
            headers.update(self._authentication_headers())
        request = Request(f"{self.base_url}{path}{suffix}", headers=headers, method="GET")
        try:
            with self._build_opener().open(request, timeout=self.timeout) as response:
                status = response.status
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            body = exc.read(MAX_ERROR_BYTES)
            detail = _error_detail(body)
            if detail:
                detail = _redact_credentials(detail, self.redacted_credentials)
            code = {
                401: "authentication_failed",
                403: "forbidden",
                404: "not_found",
                422: "invalid_request",
                429: "rate_limited",
                502: "upstream_unavailable",
                503: "service_unavailable",
                504: "upstream_timeout",
            }.get(exc.code, "http_error")
            raise ClientError(code, detail or f"request failed with HTTP {exc.code}", exc.code) from None
        except (URLError, TimeoutError, socket.timeout):
            raise ClientError("connection_error", "control plane is unreachable or timed out") from None

        if status < 200 or status >= 300:
            raise ClientError("http_error", f"request failed with HTTP {status}", status)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ClientError("response_too_large", "control-plane response exceeded 10 MiB", status)
        try:
            return _redact_credentials(
                json.loads(body.decode("utf-8")),
                self.redacted_credentials,
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ClientError("invalid_response", "control plane returned invalid JSON", status) from None

    def post_intent(self, path: str, payload: dict[str, Any]) -> Any:
        if path not in {f"{self.api_prefix}/intents", f"{self.api_prefix}/diagnoses"}:
            raise ClientError("client_error", "intent path is not allowlisted")
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(body) > MAX_INTENT_BYTES:
            raise ClientError("client_error", "intent exceeds 64 KiB")
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                **self._authentication_headers(),
            },
            method="POST",
        )
        try:
            with self._build_opener().open(request, timeout=self.timeout) as response:
                status = response.status
                response_body = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            response_body = exc.read(MAX_ERROR_BYTES)
            detail = _error_detail(response_body)
            if detail:
                detail = _redact_credentials(detail, self.redacted_credentials)
            code = {
                401: "authentication_failed",
                403: "forbidden",
                409: "conflict",
                422: "invalid_request",
                429: "rate_limited",
                502: "upstream_unavailable",
                503: "service_unavailable",
                504: "upstream_timeout",
            }.get(exc.code, "http_error")
            raise ClientError(code, detail or f"request failed with HTTP {exc.code}", exc.code) from None
        except (URLError, TimeoutError, socket.timeout):
            raise ClientError("connection_error", "control plane is unreachable or timed out") from None
        if status < 200 or status >= 300:
            raise ClientError("http_error", f"request failed with HTTP {status}", status)
        if len(response_body) > MAX_RESPONSE_BYTES:
            raise ClientError("response_too_large", "control-plane response exceeded 10 MiB", status)
        try:
            return _redact_credentials(
                json.loads(response_body.decode("utf-8")),
                self.redacted_credentials,
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ClientError("invalid_response", "control plane returned invalid JSON", status) from None


def _intent_common(args: argparse.Namespace) -> dict[str, Any]:
    if not args.confirm_submit:
        raise ClientError(
            "confirmation_required",
            "intent submission requires --confirm-submit after explicit user confirmation",
        )
    if not 8 <= len(args.reason) <= 1000:
        raise ClientError("client_error", "reason must contain 8 to 1000 characters")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}", args.idempotency_key):
        raise ClientError("client_error", "idempotency key has an invalid format")
    return {"reason": args.reason, "idempotency_key": args.idempotency_key}


def _load_policy(path: str) -> dict[str, Any]:
    try:
        stat = os.stat(path)
        if not os.path.isfile(path) or stat.st_size > MAX_INTENT_BYTES:
            raise ClientError("client_error", "policy file must be a regular JSON file up to 64 KiB")
        with open(path, "rb") as handle:
            raw = handle.read(MAX_INTENT_BYTES + 1)
    except OSError:
        raise ClientError("client_error", "policy file cannot be read") from None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ClientError("client_error", "policy file must contain valid UTF-8 JSON") from None
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        raise ClientError("client_error", "policy JSON must be an object with a name")
    if set(value) - {"name", "groups", "tag_owners", "rules", "notes"}:
        raise ClientError("client_error", "policy JSON contains unsupported fields")
    if not 1 <= len(value["name"].strip()) <= 128:
        raise ClientError("client_error", "policy name must contain 1 to 128 characters")
    groups = value.get("groups", {})
    tag_owners = value.get("tag_owners", {})
    rules = value.get("rules")
    if not isinstance(groups, dict) or len(groups) > 128:
        raise ClientError("client_error", "policy groups must be a bounded object")
    if not isinstance(tag_owners, dict) or len(tag_owners) > 128:
        raise ClientError("client_error", "policy tag_owners must be a bounded object")
    if not isinstance(rules, list) or not 1 <= len(rules) <= 256:
        raise ClientError("client_error", "policy rules must contain 1 to 256 entries")

    identifier = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}$")

    def validate_mapping(mapping: dict[str, Any], prefix: str, max_members: int) -> None:
        for key, members in mapping.items():
            if not isinstance(key, str) or not key.startswith(prefix) or not identifier.fullmatch(key):
                raise ClientError("client_error", f"policy {prefix[:-1]} names are invalid")
            if not isinstance(members, list) or not 1 <= len(members) <= max_members:
                raise ClientError("client_error", f"policy {key} members are invalid")
            if any(not isinstance(item, str) or not identifier.fullmatch(item.strip()) for item in members):
                raise ClientError("client_error", f"policy {key} contains an invalid member")

    validate_mapping(groups, "group:", 256)
    validate_mapping(tag_owners, "tag:", 64)
    referenced_groups: set[str] = set()
    referenced_tags: set[str] = set()
    port_pattern = re.compile(r"^(?:(?:tcp|udp):\d{1,5}(?:-\d{1,5})?|icmp:\*)$")
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) - {"subjects", "destinations", "ports", "via"}:
            raise ClientError("client_error", "policy rule contains unsupported fields")
        for field, minimum, maximum in (
            ("subjects", 1, 64),
            ("destinations", 1, 64),
            ("ports", 1, 64),
            ("via", 0, 16),
        ):
            entries = rule.get(field, [] if field == "via" else None)
            if not isinstance(entries, list) or not minimum <= len(entries) <= maximum:
                raise ClientError("client_error", f"policy rule {field} is invalid")
            if field == "ports":
                normalized_ports = [item.strip().lower() for item in entries if isinstance(item, str)]
                if len(normalized_ports) != len(entries) or any(
                    not port_pattern.fullmatch(item) for item in normalized_ports
                ):
                    raise ClientError("client_error", "policy rule ports contain an invalid value")
                for item in normalized_ports:
                    numbers = [int(part) for part in re.findall(r"\d+", item)]
                    if any(number < 1 or number > 65_535 for number in numbers):
                        raise ClientError("client_error", "policy rule port is outside the valid range")
                    if len(numbers) == 2 and numbers[1] < numbers[0]:
                        raise ClientError("client_error", "policy rule port range is reversed")
            elif any(
                not isinstance(item, str) or not identifier.fullmatch(item.strip())
                for item in entries
            ):
                raise ClientError("client_error", f"policy rule {field} contains an invalid value")
        if "*" in rule["subjects"] or "*" in rule["destinations"]:
            raise ClientError("client_error", "policy wildcard subjects and destinations are forbidden")
        for item in rule["subjects"] + rule["destinations"] + rule.get("via", []):
            if item.startswith("group:"):
                referenced_groups.add(item)
            if item.startswith("tag:"):
                referenced_tags.add(item)
    if referenced_groups - set(groups):
        raise ClientError("client_error", "policy references undefined groups")
    if referenced_tags - set(tag_owners):
        raise ClientError("client_error", "policy references tags without explicit owners")
    return value


def _capture(call: Any) -> dict[str, Any]:
    try:
        return {"ok": True, "status": 200, "data": call()}
    except ClientError as exc:
        result: dict[str, Any] = {"ok": False, "error": exc.code, "message": exc.message}
        if exc.status is not None:
            result["status"] = exc.status
        return result


def _health(client: ScopedAgentClient) -> dict[str, Any]:
    if client.api_version == "v2":
        raise ClientError(
            "unsupported_in_v2",
            "Health and readiness are not exposed by Agent API v2; use identity for authorization evidence",
        )
    return {
        "health": _capture(lambda: client.get(f"{client.api_prefix}/health")),
        "ready": _capture(lambda: client.get(f"{client.api_prefix}/ready")),
    }


def _overlay(client: ScopedAgentClient) -> dict[str, Any]:
    if client.api_version == "v2":
        raise ClientError(
            "unsupported_in_v2",
            "Overlay provider details are not exposed by Agent API v2",
        )
    return {
        "health": _capture(lambda: client.get(f"{client.api_prefix}/overlay/health")),
        "nodes": _capture(lambda: client.get(f"{client.api_prefix}/overlay/nodes")),
    }


def _network(client: ScopedAgentClient) -> dict[str, Any]:
    return {
        name: _capture(lambda path=path: client.get(f"{client.api_prefix}/network/{path}"))
        for name, path in (
            ("identities", "identities"),
            ("links", "links"),
            ("routes", "routes"),
            ("relays", "relays"),
            ("services", "services"),
            ("policies", "policies"),
        )
    }


def _onboarding(
    client: ScopedAgentClient,
    *,
    node_id: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Collect the two non-secret signals needed to explain onboarding.

    Device-enrollment tickets, claim tokens, bootstrap envelopes, and node
    credentials are deliberately not queried here.  A node record plus a
    matching network identity is the only evidence this external read model
    needs to report whether the control-plane and Overlay views agree.
    """
    if node_id:
        nodes = _capture(
            lambda: client.get(
                f"{client.api_prefix}/nodes/{quote(node_id, safe='')}"
            )
        )
        identities = _capture(
            lambda: _identities(client, node_id=node_id, limit=limit)
        )
    else:
        nodes = _capture(
            lambda: client.get(
                f"{client.api_prefix}/nodes", query={"limit": limit}
            )
        )
        identities = _capture(lambda: _identities(client, limit=limit))
    return {
        "nodes": nodes,
        "identities": identities,
        "enrollment_credentials": {
            "exposed": False,
            "reason": "administrator-only enrollment workflow",
        },
    }


def _identities(
    client: ScopedAgentClient,
    *,
    node_id: str | None = None,
    limit: int = 500,
) -> Any:
    query: dict[str, Any] = {"limit": limit}
    if node_id:
        query["node_id"] = node_id
    return client.get(f"{client.api_prefix}/network/identities", query=query)


def _links(
    client: ScopedAgentClient,
    *,
    source_node_id: str | None = None,
    limit: int = 1000,
) -> Any:
    query: dict[str, Any] = {"limit": limit}
    if source_node_id:
        query["source_node_id"] = source_node_id
    return client.get(f"{client.api_prefix}/network/links", query=query)


def _services(
    client: ScopedAgentClient,
    *,
    trust_domain: str | None = None,
    limit: int = 500,
) -> Any:
    """Read only the service catalog slice needed by a targeted workflow."""
    query: dict[str, Any] = {"limit": limit}
    if trust_domain:
        query["trust_domain"] = trust_domain
    return client.get(f"{client.api_prefix}/network/services", query=query)


def _routes(
    client: ScopedAgentClient,
    *,
    state: str | None = None,
    limit: int = 500,
) -> Any:
    """Read only the route catalog slice needed by a targeted workflow."""
    query: dict[str, Any] = {"limit": limit}
    if state:
        query["state"] = state
    return client.get(f"{client.api_prefix}/network/routes", query=query)


def _relays(client: ScopedAgentClient, *, limit: int = 500) -> Any:
    return client.get(f"{client.api_prefix}/network/relays", query={"limit": limit})


def _policies(client: ScopedAgentClient, *, limit: int = 100) -> Any:
    return client.get(f"{client.api_prefix}/network/policies", query={"limit": limit})


def _snapshot(client: ScopedAgentClient) -> dict[str, Any]:
    if client.api_version == "v2":
        raise ClientError(
            "unsupported_in_v2",
            "The legacy broad snapshot has no Agent API v2 response contract",
        )
    result = _health(client)
    result.update(
        {
            "nodes": _capture(
                lambda: client.get(f"{client.api_prefix}/nodes", query={"limit": 1000})
            ),
            "overlay": _overlay(client),
            "network": _network(client),
            "resource_pools": _capture(
                lambda: client.get(f"{client.api_prefix}/resource-pools", query={"limit": 1000})
            ),
            "transfers": _capture(
                lambda: client.get(f"{client.api_prefix}/transfers/overview", query={"limit": 20})
            ),
            "ingress": _capture(lambda: client.get(f"{client.api_prefix}/ingress")),
            "decisions": _capture(
                lambda: client.get(f"{client.api_prefix}/decisions", query={"limit": 50})
            ),
        }
    )
    return result


def _all_ok(value: Any) -> bool:
    if isinstance(value, dict):
        if "ok" in value and value["ok"] is not True:
            return False
        return all(_all_ok(item) for item in value.values())
    if isinstance(value, list):
        return all(_all_ok(item) for item in value)
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("VPSAGG_CONTROL_URL", ""))
    parser.add_argument(
        "--api-version",
        choices=("v2", "v1"),
        default=os.environ.get("VPSAGG_AGENT_API_VERSION", "v2").strip().lower(),
        help="select v2 workload identity (default) or explicit legacy v1; never falls back",
    )
    parser.add_argument(
        "--v2-mtls-mode",
        choices=V2_MTLS_MODES,
        default=os.environ.get("VPSAGG_AGENT_V2_MTLS_MODE", "cert-files")
        .strip()
        .lower(),
        help="use local certificate files (default) or an explicitly trusted service mesh",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("VPSAGG_TIMEOUT_SECONDS", "10")),
    )
    parser.add_argument("--allow-http", action="store_true", default=_env_bool("VPSAGG_ALLOW_HTTP"))
    parser.add_argument("--compact", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("identity")
    commands.add_parser("health")
    nodes = commands.add_parser("nodes")
    nodes.add_argument("--status", choices=NODE_STATUSES)
    nodes.add_argument("--region", type=_region_arg)
    nodes.add_argument("--limit", type=_limit_type(1000), default=100)
    node = commands.add_parser("node")
    node.add_argument("node_id", type=_node_id_arg)
    commands.add_parser("overlay")
    commands.add_parser(
        "network",
        help="broad network diagnosis; use a narrow collection command when possible",
    )
    onboarding = commands.add_parser(
        "onboarding",
        help="correlate node and Overlay identity views without reading enrollment secrets",
    )
    onboarding.add_argument("--node-id", type=_node_id_arg)
    onboarding.add_argument("--limit", type=_limit_type(1000), default=100)
    identities = commands.add_parser("identities")
    identities.add_argument("--node-id", type=_node_id_arg)
    identities.add_argument("--limit", type=_limit_type(1000), default=500)
    links = commands.add_parser("links")
    links.add_argument("--source-node-id", type=_node_id_arg)
    links.add_argument("--limit", type=_limit_type(5000), default=1000)
    services = commands.add_parser("services")
    services.add_argument("--trust-domain", dest="trust_domain", type=_trust_domain_arg)
    services.add_argument("--limit", type=_limit_type(1000), default=500)
    routes = commands.add_parser("routes")
    routes.add_argument("--state", choices=ROUTE_STATES)
    routes.add_argument("--limit", type=_limit_type(5000), default=500)
    route_read = commands.add_parser("route")
    route_read.add_argument("route_id", type=_route_id_arg)
    relays = commands.add_parser("relays")
    relays.add_argument("--limit", type=_limit_type(1000), default=500)
    policies = commands.add_parser("policies")
    policies.add_argument("--limit", type=_limit_type(1000), default=100)
    pools = commands.add_parser("pools")
    pools.add_argument("--type", choices=POOL_TYPES)
    pools.add_argument("--enabled", choices=("true", "false"))
    pools.add_argument("--limit", type=_limit_type(1000), default=100)
    transfers = commands.add_parser("transfers")
    transfers.add_argument("--limit", type=_limit_type(100), default=20)
    commands.add_parser("ingress")
    decisions = commands.add_parser("decisions")
    decisions.add_argument("--type", choices=DECISION_TYPES)
    decisions.add_argument("--limit", type=_limit_type(500), default=50)
    operation = commands.add_parser("operation")
    operation.add_argument("operation_id", type=_operation_id_arg)
    diagnose = commands.add_parser("diagnose")
    diagnose.add_argument("--surface", action="append", choices=("nodes", "overlay", "links", "routes", "relays", "services", "transfers"), default=[])
    diagnose.add_argument("--node-id", action="append", default=[])
    diagnose.add_argument("--reason", required=True)
    diagnose.add_argument("--idempotency-key", required=True)
    diagnose.add_argument("--confirm-submit", action="store_true")
    route = commands.add_parser("propose-route")
    route.add_argument("route_id", type=_route_id_arg)
    route.add_argument("--state", required=True, choices=("approved", "rejected", "withdrawn"))
    route.add_argument("--reason", required=True)
    route.add_argument("--idempotency-key", required=True)
    route.add_argument("--confirm-submit", action="store_true")
    policy = commands.add_parser("propose-policy")
    policy.add_argument("policy_file")
    policy.add_argument("--reason", required=True)
    policy.add_argument("--idempotency-key", required=True)
    policy.add_argument("--confirm-submit", action="store_true")
    commands.add_parser("snapshot")
    return parser


def run(args: argparse.Namespace, client: ScopedAgentClient) -> Any:
    _preflight_command(client.api_version, args.command)
    if args.command == "identity":
        return client.get(f"{client.api_prefix}/identity")
    if args.command == "health":
        return _health(client)
    if args.command == "nodes":
        query = {"limit": args.limit}
        if args.status:
            query["status"] = args.status
        if args.region:
            query["region"] = args.region
        return client.get(f"{client.api_prefix}/nodes", query=query)
    if args.command == "node":
        return client.get(f"{client.api_prefix}/nodes/{quote(args.node_id, safe='')}")
    if args.command == "overlay":
        return _overlay(client)
    if args.command == "network":
        return _network(client)
    if args.command == "onboarding":
        return _onboarding(client, node_id=args.node_id, limit=args.limit)
    if args.command == "identities":
        return _identities(client, node_id=args.node_id, limit=args.limit)
    if args.command == "links":
        return _links(
            client,
            source_node_id=args.source_node_id,
            limit=args.limit,
        )
    if args.command == "services":
        return _services(client, trust_domain=args.trust_domain, limit=args.limit)
    if args.command == "routes":
        return _routes(client, state=args.state, limit=args.limit)
    if args.command == "route":
        return client.get(
            f"{client.api_prefix}/network/routes/{quote(args.route_id, safe='')}"
        )
    if args.command == "relays":
        return _relays(client, limit=args.limit)
    if args.command == "policies":
        return _policies(client, limit=args.limit)
    if args.command == "pools":
        if client.api_version == "v2":
            raise ClientError("unsupported_in_v2", "Resource pools are not exposed by Agent API v2")
        query = {"limit": args.limit}
        if args.type:
            query["pool_type"] = args.type
        if args.enabled:
            query["enabled"] = args.enabled
        return client.get(f"{client.api_prefix}/resource-pools", query=query)
    if args.command == "transfers":
        if client.api_version == "v2":
            raise ClientError("unsupported_in_v2", "Transfer overview is not exposed by Agent API v2")
        return client.get(f"{client.api_prefix}/transfers/overview", query={"limit": args.limit})
    if args.command == "ingress":
        if client.api_version == "v2":
            raise ClientError("unsupported_in_v2", "Ingress is not exposed by Agent API v2")
        return client.get(f"{client.api_prefix}/ingress")
    if args.command == "decisions":
        if client.api_version == "v2":
            raise ClientError("unsupported_in_v2", "Decisions are not exposed by Agent API v2")
        query = {"limit": args.limit}
        if args.type:
            query["decision_type"] = args.type
        return client.get(f"{client.api_prefix}/decisions", query=query)
    if args.command == "operation":
        return client.get(f"{client.api_prefix}/operations/{quote(args.operation_id, safe='')}")
    if args.command == "diagnose":
        payload = {
            **_intent_common(args),
            "kind": "diagnosis",
            "parameters": {"surfaces": args.surface, "node_ids": args.node_id},
        }
        return client.post_intent(f"{client.api_prefix}/diagnoses", payload)
    if args.command == "propose-route":
        payload = {
            **_intent_common(args),
            "kind": "route_change",
            "target_id": args.route_id,
            "parameters": {"state": args.state},
        }
        return client.post_intent(f"{client.api_prefix}/intents", payload)
    if args.command == "propose-policy":
        policy = _load_policy(args.policy_file)
        payload = {
            **_intent_common(args),
            "kind": "policy_propose",
            "target_id": policy["name"],
            "parameters": policy,
        }
        return client.post_intent(f"{client.api_prefix}/intents", payload)
    if args.command == "snapshot":
        return _snapshot(client)
    raise ClientError("client_error", "unknown command")


def main() -> int:
    try:
        parser = build_parser()
        args = parser.parse_args()
        if not math.isfinite(args.timeout) or args.timeout < 1 or args.timeout > 60:
            raise ClientError("configuration_error", "timeout must be between 1 and 60 seconds")
        _preflight_command(args.api_version, args.command)
        client = ScopedAgentClient(
            args.url,
            timeout=args.timeout,
            allow_http=args.allow_http,
            api_version=args.api_version,
            agent_api_key=os.environ.get("VPSAGG_AGENT_API_KEY", "").strip(),
            workload_token=os.environ.get("VPSAGG_AGENT_V2_TOKEN", "").strip(),
            mtls_mode=args.v2_mtls_mode,
            certificate_file=os.environ.get(
                "VPSAGG_AGENT_V2_CERT_FILE", ""
            ).strip(),
            private_key_file=os.environ.get(
                "VPSAGG_AGENT_V2_KEY_FILE", ""
            ).strip(),
            ca_file=os.environ.get("VPSAGG_AGENT_V2_CA_FILE", "").strip(),
            expected_certificate_sha256=os.environ.get(
                "VPSAGG_AGENT_V2_CERT_SHA256", ""
            ).strip(),
            private_key_password=os.environ.get(
                "VPSAGG_AGENT_V2_KEY_PASSWORD", ""
            ),
        )
        result = run(args, client)
        print(json.dumps(result, ensure_ascii=False, indent=None if args.compact else 2, sort_keys=True))
        return 0 if _all_ok(result) else 1
    except ClientError as exc:
        payload: dict[str, Any] = {"ok": False, "error": exc.code, "message": exc.message}
        if exc.status is not None:
            payload["status"] = exc.status
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 2 if exc.code in {
            "configuration_error",
            "unsafe_transport",
            "client_error",
            "unsupported_in_v2",
            "unsupported_in_v1",
        } else 1
    except ValueError:
        print(json.dumps({"ok": False, "error": "configuration_error", "message": "invalid numeric configuration"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
