"""Domain-separated encryption for write-only DNS provider credentials."""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


class NetworkDomainCredentialConfigurationError(RuntimeError):
    pass


class NetworkDomainCredentialCipher:
    def __init__(self, key: str | None = None) -> None:
        raw = (settings.api.secret_key if key is None else key).strip().encode("utf-8")
        if len(raw) < 32:
            raise NetworkDomainCredentialConfigurationError(
                "network domain credential encryption is unavailable"
            )
        derived = hashlib.sha256(
            b"vpsaggregation/network-domain/dns-credential/v1\x00" + raw
        ).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def encrypt(self, token: str) -> str:
        value = token.strip()
        if not value or len(value.encode("utf-8")) > 1024:
            raise ValueError("invalid DNS provider credential")
        return "fernet:v1:" + self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        prefix = "fernet:v1:"
        if not ciphertext.startswith(prefix):
            raise NetworkDomainCredentialConfigurationError(
                "unsupported DNS credential encryption version"
            )
        try:
            return self._fernet.decrypt(
                ciphertext[len(prefix) :].encode("ascii")
            ).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError):
            raise NetworkDomainCredentialConfigurationError(
                "DNS credential cannot be authenticated"
            ) from None
