"""Fernet encryption boundary for storage connector credentials."""
from __future__ import annotations

import json
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr, ValidationError

from app.core.config import settings
from app.models.storage_connector import StorageConnectorCredentials


class StorageCredentialError(Exception):
    """Base class with messages safe for fixed route mapping."""


class StorageCredentialKeyUnavailableError(StorageCredentialError):
    pass


class StorageCredentialDecryptionError(StorageCredentialError):
    pass


class StorageCredentialCipher:
    MAX_PLAINTEXT_BYTES = 64 * 1024

    def __init__(self, key: SecretStr | str | None = None) -> None:
        configured = settings.storage.credential_key if key is None else key
        raw_key = (
            configured.get_secret_value()
            if isinstance(configured, SecretStr)
            else str(configured or "")
        ).strip()
        try:
            self._fernet: Optional[Fernet] = Fernet(raw_key.encode("ascii")) if raw_key else None
        except (UnicodeEncodeError, ValueError):
            self._fernet = None

    @property
    def available(self) -> bool:
        return self._fernet is not None

    def encrypt(self, credentials: StorageConnectorCredentials | None) -> Optional[str]:
        if credentials is None or not credentials.has_values():
            return None
        if self._fernet is None:
            raise StorageCredentialKeyUnavailableError

        plaintext = json.dumps(
            credentials.to_plain_dict(),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(plaintext) > self.MAX_PLAINTEXT_BYTES:
            raise ValueError("storage connector credentials are too large")
        return self._fernet.encrypt(plaintext).decode("ascii")

    def decrypt(self, encrypted: Optional[str]) -> StorageConnectorCredentials:
        if not encrypted:
            return StorageConnectorCredentials()
        if self._fernet is None:
            raise StorageCredentialKeyUnavailableError

        try:
            plaintext = self._fernet.decrypt(
                encrypted.encode("ascii"),
                ttl=None,
            )
            if len(plaintext) > self.MAX_PLAINTEXT_BYTES:
                raise StorageCredentialDecryptionError
            payload = json.loads(plaintext.decode("utf-8"))
            if not isinstance(payload, dict):
                raise StorageCredentialDecryptionError
            return StorageConnectorCredentials.model_validate(payload)
        except StorageCredentialDecryptionError:
            raise
        except (InvalidToken, UnicodeError, ValueError, TypeError, ValidationError):
            raise StorageCredentialDecryptionError from None
