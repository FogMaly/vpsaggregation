"""Strict v2 short-lived authorization for identity-bound data transfers."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from typing import Any


TRANSFER_TOKEN_VERSION = 2
DEFAULT_TTL_SECONDS = 60
MAX_TTL_SECONDS = 60
# Keep this below the 60-second capability lifetime while tolerating ordinary
# VM/RTC drift between independently managed Provider and controller hosts.
MAX_CLOCK_SKEW_SECONDS = 15
MAX_TOKEN_LENGTH = 8192
_RANGE_CLAIMS = ("range_start", "range_length")
_OVERLAY_AUTHORITY_CLAIMS = (
    "overlay_provider",
    "provider_peer_id",
    "consumer_peer_id",
)
_REQUIRED_CLAIMS = (
    "ver",
    "iat",
    "provider_id",
    "consumer_id",
    "content_hash",
    "plan_id",
    "exp",
    *_OVERLAY_AUTHORITY_CLAIMS,
    *_RANGE_CLAIMS,
)
_ALLOWED_CLAIMS = frozenset(_REQUIRED_CLAIMS)
MAX_TRANSFER_OFFSET = (1 << 63) - 1
MAX_HEADSCALE_PEER_ID = (1 << 63) - 1
_HEADSCALE_PEER_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")
_SUPPORTED_OVERLAY_PROVIDERS = frozenset({"headscale", "direct_https"})
MAX_DIRECT_HTTPS_NODE_ID_LENGTH = 128


class TransferTokenError(ValueError):
    """Base class for transfer-token validation failures."""


class InvalidTransferToken(TransferTokenError):
    """Raised when a token is malformed, tampered with, or out of scope."""


class ExpiredTransferToken(TransferTokenError):
    """Raised when a validly signed token has expired."""


def _secret_bytes(node_token: str | bytes) -> bytes:
    if isinstance(node_token, str):
        secret = node_token.encode("utf-8")
    elif isinstance(node_token, bytes):
        secret = node_token
    else:
        raise TypeError("node_token must be str or bytes")
    if not secret:
        raise ValueError("node_token must not be empty")
    return secret


def _scope_value(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    normalized = value.strip()
    if name == "content_hash":
        prefix, separator, digest = normalized.partition(":")
        if separator and prefix.lower() == "sha256":
            normalized = f"sha256:{digest.lower()}"
    return normalized


def _overlay_provider_value(value: Any) -> str:
    if not isinstance(value, str) or value not in _SUPPORTED_OVERLAY_PROVIDERS:
        raise ValueError("overlay_provider must be headscale or direct_https")
    return value


def _headscale_peer_id_value(name: str, value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _HEADSCALE_PEER_ID_RE.fullmatch(value)
        or int(value) > MAX_HEADSCALE_PEER_ID
    ):
        raise ValueError(f"{name} must be a canonical Headscale peer ID")
    return value


def _direct_https_peer_id_value(name: str, value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > MAX_DIRECT_HTTPS_NODE_ID_LENGTH
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise ValueError(f"{name} must be a canonical direct_https node ID")
    return value


def _peer_id_value(name: str, value: Any, *, overlay_provider: str) -> str:
    if overlay_provider == "direct_https":
        return _direct_https_peer_id_value(name, value)
    return _headscale_peer_id_value(name, value)


def _timestamp(value: datetime | int | float | None) -> int:
    if value is None:
        return int(time.time())
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp())
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("timestamp must be a datetime or Unix timestamp")
    return int(value)


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    if not value or "=" in value:
        raise InvalidTransferToken("invalid transfer token encoding")
    try:
        raw = value.encode("ascii")
        decoded = base64.b64decode(raw + b"=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise InvalidTransferToken("invalid transfer token encoding") from exc
    if not hmac.compare_digest(_b64url_encode(decoded), value):
        raise InvalidTransferToken("non-canonical transfer token encoding")
    return decoded


def _reject_duplicate_claims(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    claims: dict[str, Any] = {}
    for key, value in pairs:
        if key in claims:
            raise InvalidTransferToken("duplicate transfer token claim")
        claims[key] = value
    return claims


def _scope_matches(actual: str, expected: str) -> bool:
    """Compare arbitrary Unicode scopes in constant time over UTF-8 bytes."""
    return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))


def issue_transfer_token(
    node_token: str | bytes,
    *,
    provider_id: str,
    consumer_id: str,
    content_hash: str,
    plan_id: str,
    overlay_provider: str,
    provider_peer_id: str,
    consumer_peer_id: str,
    expires_at: datetime | int | float | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: datetime | int | float | None = None,
    range_start: int,
    range_length: int,
) -> str:
    """Issue a v2 HMAC-SHA256 token with a hard 60-second lifetime ceiling."""
    issued_at = _timestamp(now)
    if issued_at < 0:
        raise ValueError("now must be a non-negative Unix timestamp")
    if expires_at is None:
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, int)
            or not 1 <= ttl_seconds <= MAX_TTL_SECONDS
        ):
            raise ValueError(
                f"ttl_seconds must be an integer between 1 and {MAX_TTL_SECONDS}"
            )
        expires = issued_at + ttl_seconds
    else:
        expires = _timestamp(expires_at)
    lifetime = expires - issued_at
    if not 1 <= lifetime <= MAX_TTL_SECONDS:
        raise ValueError(
            f"transfer token lifetime must be between 1 and {MAX_TTL_SECONDS} seconds"
        )

    normalized_provider_id = _scope_value("provider_id", provider_id)
    normalized_consumer_id = _scope_value("consumer_id", consumer_id)
    normalized_overlay_provider = _overlay_provider_value(overlay_provider)
    normalized_provider_peer_id = _peer_id_value(
        "provider_peer_id",
        provider_peer_id,
        overlay_provider=normalized_overlay_provider,
    )
    normalized_consumer_peer_id = _peer_id_value(
        "consumer_peer_id",
        consumer_peer_id,
        overlay_provider=normalized_overlay_provider,
    )
    if normalized_overlay_provider == "direct_https":
        if normalized_provider_peer_id != normalized_provider_id:
            raise ValueError(
                "direct_https provider_peer_id must match provider_id"
            )
        if normalized_consumer_peer_id != normalized_consumer_id:
            raise ValueError(
                "direct_https consumer_peer_id must match consumer_id"
            )

    claims = {
        "ver": TRANSFER_TOKEN_VERSION,
        "iat": issued_at,
        "provider_id": normalized_provider_id,
        "consumer_id": normalized_consumer_id,
        "content_hash": _scope_value("content_hash", content_hash),
        "plan_id": _scope_value("plan_id", plan_id),
        "overlay_provider": normalized_overlay_provider,
        "provider_peer_id": normalized_provider_peer_id,
        "consumer_peer_id": normalized_consumer_peer_id,
        "exp": expires,
    }
    if (
        isinstance(range_start, bool)
        or isinstance(range_length, bool)
        or not isinstance(range_start, int)
        or not isinstance(range_length, int)
        or range_start < 0
        or range_length < 0
        or range_start > MAX_TRANSFER_OFFSET
        or range_length > MAX_TRANSFER_OFFSET
        or range_start + range_length > MAX_TRANSFER_OFFSET
    ):
        raise ValueError("transfer token byte range is invalid")
    claims.update(
        {
            "range_start": range_start,
            "range_length": range_length,
        }
    )
    payload = json.dumps(claims, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded_payload = _b64url_encode(payload)
    signature = hmac.new(_secret_bytes(node_token), encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded_payload}.{_b64url_encode(signature)}"


def verify_transfer_token(
    token: str,
    node_token: str | bytes,
    *,
    provider_id: str,
    consumer_id: str,
    content_hash: str,
    plan_id: str,
    overlay_provider: str | None = None,
    provider_peer_id: str | None = None,
    consumer_peer_id: str | None = None,
    now: datetime | int | float | None = None,
) -> dict[str, Any]:
    """Verify v2 timing, signature, authority claims, and request scope."""
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise InvalidTransferToken("invalid transfer token")
    parts = token.split(".")
    if len(parts) != 2:
        raise InvalidTransferToken("invalid transfer token format")
    encoded_payload, encoded_signature = parts
    signature = _b64url_decode(encoded_signature)
    if len(signature) != hashlib.sha256().digest_size:
        raise InvalidTransferToken("invalid transfer token signature")
    expected_signature = hmac.new(
        _secret_bytes(node_token), encoded_payload.encode("ascii", errors="strict"), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(signature, expected_signature):
        raise InvalidTransferToken("invalid transfer token signature")

    payload = _b64url_decode(encoded_payload)
    try:
        claims = json.loads(payload.decode("utf-8"), object_pairs_hook=_reject_duplicate_claims)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidTransferToken("invalid transfer token payload") from exc
    if not isinstance(claims, dict) or any(name not in claims for name in _REQUIRED_CLAIMS):
        raise InvalidTransferToken("transfer token is missing required claims")
    if not set(claims).issubset(_ALLOWED_CLAIMS):
        raise InvalidTransferToken("transfer token contains unsupported claims")

    try:
        token_overlay_provider = _overlay_provider_value(claims["overlay_provider"])
        _peer_id_value(
            "provider_peer_id",
            claims["provider_peer_id"],
            overlay_provider=token_overlay_provider,
        )
        _peer_id_value(
            "consumer_peer_id",
            claims["consumer_peer_id"],
            overlay_provider=token_overlay_provider,
        )
    except ValueError as exc:
        raise InvalidTransferToken(str(exc)) from exc

    range_start = claims["range_start"]
    range_length = claims["range_length"]
    if (
        isinstance(range_start, bool)
        or isinstance(range_length, bool)
        or not isinstance(range_start, int)
        or not isinstance(range_length, int)
        or range_start < 0
        or range_length < 0
        or range_start > MAX_TRANSFER_OFFSET
        or range_length > MAX_TRANSFER_OFFSET
        or range_start + range_length > MAX_TRANSFER_OFFSET
    ):
        raise InvalidTransferToken("transfer token byte range is invalid")

    version = claims["ver"]
    if type(version) is not int or version != TRANSFER_TOKEN_VERSION:
        raise InvalidTransferToken("unsupported transfer token version")
    issued_at = claims["iat"]
    if type(issued_at) is not int or issued_at < 0:
        raise InvalidTransferToken("invalid transfer token issued-at time")
    exp = claims["exp"]
    if type(exp) is not int:
        raise InvalidTransferToken("invalid transfer token expiry")
    lifetime = exp - issued_at
    if not 1 <= lifetime <= MAX_TTL_SECONDS:
        raise InvalidTransferToken("invalid transfer token lifetime")
    verified_at = _timestamp(now)
    if issued_at > verified_at + MAX_CLOCK_SKEW_SECONDS:
        raise InvalidTransferToken("transfer token issued-at time is in the future")
    if exp <= verified_at:
        raise ExpiredTransferToken("transfer token has expired")

    expected_scope = {
        "provider_id": _scope_value("provider_id", provider_id),
        "consumer_id": _scope_value("consumer_id", consumer_id),
        "content_hash": _scope_value("content_hash", content_hash),
        "plan_id": _scope_value("plan_id", plan_id),
    }
    for name, expected in expected_scope.items():
        actual = claims.get(name)
        if not isinstance(actual, str) or not _scope_matches(actual, expected):
            raise InvalidTransferToken(f"transfer token {name} scope mismatch")

    if token_overlay_provider == "direct_https":
        if not _scope_matches(claims["provider_peer_id"], expected_scope["provider_id"]):
            raise InvalidTransferToken("transfer token provider_peer_id scope mismatch")
        if not _scope_matches(claims["consumer_peer_id"], expected_scope["consumer_id"]):
            raise InvalidTransferToken("transfer token consumer_peer_id scope mismatch")

    expected_overlay_values = (overlay_provider, provider_peer_id, consumer_peer_id)
    if any(value is not None for value in expected_overlay_values):
        if any(value is None for value in expected_overlay_values):
            raise ValueError("all expected Overlay authority values must be supplied")
        try:
            expected_overlay_provider = _overlay_provider_value(overlay_provider)
            expected_provider_peer_id = _peer_id_value(
                "provider_peer_id",
                provider_peer_id,
                overlay_provider=expected_overlay_provider,
            )
            expected_consumer_peer_id = _peer_id_value(
                "consumer_peer_id",
                consumer_peer_id,
                overlay_provider=expected_overlay_provider,
            )
        except ValueError as exc:
            raise ValueError(f"invalid expected Overlay authority: {exc}") from exc
        for name, expected in {
            "overlay_provider": expected_overlay_provider,
            "provider_peer_id": expected_provider_peer_id,
            "consumer_peer_id": expected_consumer_peer_id,
        }.items():
            actual = claims[name]
            if not isinstance(actual, str) or not _scope_matches(actual, expected):
                raise InvalidTransferToken(f"transfer token {name} scope mismatch")
    return claims


UPLOAD_TOKEN_VERSION = "upload-v1"
UPLOAD_TOKEN_MAX_TTL_SECONDS = 86400
_UPLOAD_ALLOWED_OPS = frozenset(
    {"chunk_put", "chunk_get", "assemble", "cleanup", "relay_put", "relay_get", "relay_ack"}
)


def issue_upload_token(
    node_token: str | bytes,
    *,
    provider_id: str,
    op: str,
    upload_id: str = "",
    content_hash: str = "",
    size_bytes: int = 0,
    chunk_size: int = 0,
    lane_index: int = 0,
    lane_count: int = 0,
    ttl_seconds: int = 600,
    now: datetime | int | float | None = None,
) -> str:
    """Sign a short-lived HMAC-SHA256 capability token for multi-node Provider uploads/sync/cleanup."""
    if op not in _UPLOAD_ALLOWED_OPS:
        raise ValueError(f"unsupported upload token op: {op}")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= UPLOAD_TOKEN_MAX_TTL_SECONDS:
        raise ValueError(f"upload token ttl_seconds must be between 1 and {UPLOAD_TOKEN_MAX_TTL_SECONDS}")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
        raise ValueError("upload token size_bytes must be a non-negative integer")
    if op == "chunk_put" and not (
        size_bytes > 0 and 0 < chunk_size <= 64 * 1024**2 and 0 <= lane_index < lane_count <= 8
    ):
        raise ValueError("upload token requires a valid chunk size and lane")
    issued_at = _timestamp(now)
    claims = {
        "ver": UPLOAD_TOKEN_VERSION,
        "op": op,
        "provider_id": _scope_value("provider_id", provider_id),
        "upload_id": str(upload_id or "").strip(),
        "content_hash": _scope_value("content_hash", content_hash) if content_hash else "",
        "size_bytes": size_bytes,
        "chunk_size": chunk_size,
        "lane_index": lane_index,
        "lane_count": lane_count,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
    }
    raw_payload = json.dumps(claims, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded_payload = _b64url_encode(raw_payload)
    signature = hmac.new(
        _secret_bytes(node_token),
        encoded_payload.encode("ascii", errors="strict"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_b64url_encode(signature)}"


def verify_upload_token(
    token: str,
    node_token: str | bytes,
    *,
    provider_id: str,
    op: str,
    upload_id: str | None = None,
    content_hash: str | None = None,
    now: datetime | int | float | None = None,
) -> dict[str, Any]:
    """Verify an upload/peer-sync/cleanup capability token bound to one Provider."""
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise InvalidTransferToken("invalid upload token")
    parts = token.split(".")
    if len(parts) != 2:
        raise InvalidTransferToken("invalid upload token format")
    encoded_payload, encoded_signature = parts
    signature = _b64url_decode(encoded_signature)
    if len(signature) != hashlib.sha256().digest_size:
        raise InvalidTransferToken("invalid upload token signature")
    expected_signature = hmac.new(
        _secret_bytes(node_token),
        encoded_payload.encode("ascii", errors="strict"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(signature, expected_signature):
        raise InvalidTransferToken("invalid upload token signature")
    try:
        claims = json.loads(_b64url_decode(encoded_payload).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidTransferToken("invalid upload token payload") from exc
    if not isinstance(claims, dict) or claims.get("ver") != UPLOAD_TOKEN_VERSION:
        raise InvalidTransferToken("unsupported upload token version")
    if claims.get("op") != op:
        raise InvalidTransferToken("upload token op mismatch")
    issued_at = claims.get("iat")
    exp = claims.get("exp")
    if type(issued_at) is not int or type(exp) is not int or not 1 <= exp - issued_at <= UPLOAD_TOKEN_MAX_TTL_SECONDS:
        raise InvalidTransferToken("invalid upload token timing")
    verified_at = _timestamp(now)
    if issued_at > verified_at + MAX_CLOCK_SKEW_SECONDS:
        raise InvalidTransferToken("upload token issued in the future")
    if exp <= verified_at:
        raise ExpiredTransferToken("upload token expired")
    if not _scope_matches(str(claims.get("provider_id", "")), _scope_value("provider_id", provider_id)):
        raise InvalidTransferToken("upload token provider_id mismatch")
    if upload_id is not None and not _scope_matches(str(claims.get("upload_id", "")), str(upload_id).strip()):
        raise InvalidTransferToken("upload token upload_id mismatch")
    if content_hash is not None:
        expected_hash = _scope_value("content_hash", content_hash)
        if not _scope_matches(str(claims.get("content_hash", "")), expected_hash):
            raise InvalidTransferToken("upload token content_hash mismatch")
    return claims
