"""Strict parsing and canonicalization for file-manifest access policies."""
from __future__ import annotations

import json
import math
import re
from typing import Any


MAX_ALLOWED_PRINCIPALS = 256
MAX_POLICY_JSON_BYTES = 4096
MAX_PRINCIPAL_LENGTH = 320
_PRINCIPAL_PREFIXES = frozenset({"node", "user", "group"})
_TRUST_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*$"
)


class FileAccessPolicyError(ValueError):
    """A persisted or submitted manifest policy is malformed."""


def validate_file_principal(value: str) -> str:
    if not isinstance(value, str) or value != value.strip() or not value:
        raise FileAccessPolicyError("file principal is invalid")
    if len(value) > MAX_PRINCIPAL_LENGTH or any(
        ord(character) < 0x20 or ord(character) == 0x7F for character in value
    ):
        raise FileAccessPolicyError("file principal is invalid")
    prefix, separator, subject = value.partition(":")
    if not separator or prefix not in _PRINCIPAL_PREFIXES or not subject:
        raise FileAccessPolicyError("file principal is invalid")
    return value


def validate_file_trust_domain(value: str) -> str:
    if not isinstance(value, str):
        raise FileAccessPolicyError("file trust domain is invalid")
    normalized = value.strip().lower().rstrip(".")
    if value != normalized or not _TRUST_DOMAIN_RE.fullmatch(normalized):
        raise FileAccessPolicyError("file trust domain is invalid")
    return normalized


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parse_allowed_file_principals(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_POLICY_JSON_BYTES:
        raise FileAccessPolicyError("allowed file principals are invalid")
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        raise FileAccessPolicyError("allowed file principals are invalid") from None
    if not isinstance(parsed, list) or len(parsed) > MAX_ALLOWED_PRINCIPALS:
        raise FileAccessPolicyError("allowed file principals are invalid")
    principals = tuple(validate_file_principal(item) for item in parsed)
    if len(set(principals)) != len(principals):
        raise FileAccessPolicyError("allowed file principals are invalid")
    return principals


def canonical_allowed_file_principals(value: str) -> str:
    return _canonical_json(list(parse_allowed_file_principals(value)))


def _valid_posture_scalar(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, (str, int, bool))


def parse_required_file_posture(value: str) -> dict[str, Any]:
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_POLICY_JSON_BYTES:
        raise FileAccessPolicyError("required file posture is invalid")
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        raise FileAccessPolicyError("required file posture is invalid") from None
    if not isinstance(parsed, dict) or len(parsed) > 64:
        raise FileAccessPolicyError("required file posture is invalid")
    forbidden = ("token", "secret", "password", "credential", "private", "key")
    for key, expected in parsed.items():
        if (
            not isinstance(key, str)
            or not key
            or len(key) > 128
            or key != key.strip()
            or any(marker in key.lower() for marker in forbidden)
        ):
            raise FileAccessPolicyError("required file posture is invalid")
        if isinstance(expected, list):
            if not expected or len(expected) > 64 or any(
                not _valid_posture_scalar(item) for item in expected
            ):
                raise FileAccessPolicyError("required file posture is invalid")
        elif isinstance(expected, dict):
            if not expected or set(expected) - {"eq", "gte", "lte"} or any(
                not _valid_posture_scalar(item) for item in expected.values()
            ):
                raise FileAccessPolicyError("required file posture is invalid")
        elif not _valid_posture_scalar(expected):
            raise FileAccessPolicyError("required file posture is invalid")
    return parsed


def canonical_required_file_posture(value: str) -> str:
    return _canonical_json(parse_required_file_posture(value))


def normalized_file_access_policy(
    *,
    created_by: str,
    owner_principal: str | None,
    trust_domain: str,
    allowed_principals_json: str | None,
    required_posture_json: str,
) -> dict[str, str]:
    owner = validate_file_principal(owner_principal or f"node:{created_by}")
    return {
        "owner_principal": owner,
        "trust_domain": validate_file_trust_domain(trust_domain),
        "allowed_principals_json": canonical_allowed_file_principals(
            allowed_principals_json if allowed_principals_json is not None else "[]"
        ),
        "required_posture_json": canonical_required_file_posture(required_posture_json),
    }
