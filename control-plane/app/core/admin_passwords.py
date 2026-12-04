"""Versioned administrator password hashing with legacy scrypt migration."""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import Type

from app.core.config import settings


LEGACY_SCRYPT_N = 2**14
LEGACY_SCRYPT_R = 8
LEGACY_SCRYPT_P = 1
LEGACY_SCRYPT_DKLEN = 32


def _argon2_parameters() -> tuple[int, int, int]:
    return (
        settings.api.password_argon2_time_cost,
        settings.api.password_argon2_memory_kib,
        settings.api.password_argon2_parallelism,
    )


@lru_cache(maxsize=16)
def _argon2_hasher(parameters: tuple[int, int, int]) -> PasswordHasher:
    time_cost, memory_cost, parallelism = parameters
    return PasswordHasher(
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=32,
        salt_len=16,
        type=Type.ID,
    )


@lru_cache(maxsize=16)
def _hash_gate(limit: int) -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(max(1, limit))


def _with_hash_budget(function, *args):  # type: ignore[no-untyped-def]
    with _hash_gate(settings.api.password_hash_concurrency):
        return function(*args)


def _decode_part(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _scrypt(password: bytes, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, dklen=dklen)


def _verify_legacy_scrypt(password: str, encoded: str) -> bool:
    try:
        algorithm, n_raw, r_raw, p_raw, salt_raw, expected_raw = encoded.split("$", 5)
        n, r, p = int(n_raw), int(r_raw), int(p_raw)
        if algorithm != "scrypt" or (n, r, p) != (
            LEGACY_SCRYPT_N,
            LEGACY_SCRYPT_R,
            LEGACY_SCRYPT_P,
        ):
            return False
        salt = _decode_part(salt_raw)
        expected = _decode_part(expected_raw)
        if len(salt) != 16 or len(expected) != LEGACY_SCRYPT_DKLEN:
            return False
        actual = _with_hash_budget(
            _scrypt,
            password.encode("utf-8"),
            salt,
            n,
            r,
            p,
            len(expected),
        )
        return secrets.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def legacy_scrypt_hash(password: str, *, salt: bytes | None = None) -> str:
    """Encode the pre-0046 format for compatibility tests and migration."""
    salt = salt or secrets.token_bytes(16)
    derived = _with_hash_budget(
        _scrypt,
        password.encode("utf-8"),
        salt,
        LEGACY_SCRYPT_N,
        LEGACY_SCRYPT_R,
        LEGACY_SCRYPT_P,
        LEGACY_SCRYPT_DKLEN,
    )
    encoded_salt = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    encoded_hash = base64.urlsafe_b64encode(derived).decode("ascii").rstrip("=")
    return (
        f"scrypt${LEGACY_SCRYPT_N}${LEGACY_SCRYPT_R}${LEGACY_SCRYPT_P}"
        f"${encoded_salt}${encoded_hash}"
    )


def hash_password(password: str) -> str:
    """Hash all new passwords with an encoded Argon2id parameter set."""
    hasher = _argon2_hasher(_argon2_parameters())
    return _with_hash_budget(hasher.hash, password)


def verify_password(password: str, encoded: str) -> bool:
    valid, _replacement = verify_password_with_upgrade(password, encoded)
    return valid


def verify_password_with_upgrade(password: str, encoded: str) -> tuple[bool, str | None]:
    """Verify a password and return a replacement hash only after success."""
    if encoded.startswith("scrypt$"):
        valid = _verify_legacy_scrypt(password, encoded)
        return (True, hash_password(password)) if valid else (False, None)

    if not encoded.startswith("$argon2id$"):
        # Unknown and weaker Argon2 variants are never accepted implicitly.
        _dummy_argon2_verify(password)
        return False, None

    hasher = _argon2_hasher(_argon2_parameters())
    try:
        valid = bool(_with_hash_budget(hasher.verify, encoded, password))
    except (InvalidHashError, VerificationError, VerifyMismatchError):
        return False, None
    if not valid:
        return False, None
    replacement = hash_password(password) if hasher.check_needs_rehash(encoded) else None
    return True, replacement


@lru_cache(maxsize=16)
def _dummy_hash(parameters: tuple[int, int, int]) -> str:
    hasher = _argon2_hasher(parameters)
    return _with_hash_budget(hasher.hash, "vpsaggregation-invalid-login")


def _dummy_argon2_verify(password: str) -> None:
    hasher = _argon2_hasher(_argon2_parameters())
    try:
        _with_hash_budget(hasher.verify, _dummy_hash(_argon2_parameters()), password)
    except (InvalidHashError, VerificationError, VerifyMismatchError):
        pass


def dummy_password_hash() -> str:
    return _dummy_hash(_argon2_parameters())


def password_algorithm(encoded: str) -> str:
    if encoded.startswith("$argon2id$"):
        return "argon2id"
    if encoded.startswith("scrypt$"):
        return "legacy_scrypt"
    return "unknown"
