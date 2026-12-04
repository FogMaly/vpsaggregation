"""Keyed hashing and controlled recovery for per-node bearer credentials."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from app.core.config import settings


TOKEN_PREFIX = "vpsn"
TOKEN_PATTERN = re.compile(r"^vpsn\.v([1-9][0-9]{0,6})\.([A-Za-z0-9_-]{43})$")


class NodeCredentialError(ValueError):
    pass


class NodeCredentialKeyUnavailable(NodeCredentialError):
    pass


class NodeCredentialRecoveryError(NodeCredentialError):
    pass


@dataclass(frozen=True)
class NodeCredentialMaterial:
    token: str
    token_hash: str
    token_prefix: str
    version: int
    legacy_ciphertext: str | None = None


class NodeCredentialManager:
    """Keep database rows non-replayable while supporting controlled rotation."""

    def __init__(self, key: SecretStr | str | None = None) -> None:
        configured = settings.node_credential.hmac_key if key is None else key
        raw = configured.get_secret_value() if isinstance(configured, SecretStr) else str(configured or "")
        raw = raw.strip() or settings.api.secret_key.strip()
        if not raw and settings.environment.strip().lower() in {
            "development",
            "dev",
            "local",
            "test",
            "testing",
        }:
            raw = "vpsaggregation-local-node-credential-key-only"
        if len(raw.encode("utf-8")) < 32:
            raise NodeCredentialKeyUnavailable("node credential key must contain at least 32 bytes")
        self._key = raw.encode("utf-8")
        fernet_key = base64.urlsafe_b64encode(
            hashlib.sha256(b"vpsaggregation/node-token/legacy-encryption\x00" + self._key).digest()
        )
        self._fernet = Fernet(fernet_key)

    @staticmethod
    def _validate_node_id(node_id: str) -> str:
        if not isinstance(node_id, str) or not 1 <= len(node_id.encode("utf-8")) <= 128:
            raise NodeCredentialError("node_id is invalid for credential derivation")
        return node_id

    def token_hash(self, token: str) -> str:
        if not isinstance(token, str) or not 16 <= len(token.encode("utf-8")) <= 256:
            raise NodeCredentialError("node credential has an invalid length")
        return hmac.new(
            self._key,
            b"vpsaggregation/node-token/lookup\x00" + token.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def token_prefix(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]

    def derive(self, node_id: str, version: int) -> NodeCredentialMaterial:
        node_id = self._validate_node_id(node_id)
        if isinstance(version, bool) or not 1 <= version <= 1_000_000:
            raise NodeCredentialError("node credential version is invalid")
        digest = hmac.new(
            self._key,
            f"vpsaggregation/node-token/derive\x00{node_id}\x00{version}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
        secret = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        token = f"{TOKEN_PREFIX}.v{version}.{secret}"
        return NodeCredentialMaterial(
            token=token,
            token_hash=self.token_hash(token),
            token_prefix=self.token_prefix(token),
            version=version,
        )

    def protect_legacy(self, token: str) -> NodeCredentialMaterial:
        """Protect an existing random token during a no-downtime migration."""
        token_hash = self.token_hash(token)
        return NodeCredentialMaterial(
            token=token,
            token_hash=token_hash,
            token_prefix=self.token_prefix(token),
            version=0,
            legacy_ciphertext=self._fernet.encrypt(token.encode("utf-8")).decode("ascii"),
        )

    def verify(self, node: object, token: str) -> bool:
        stored_hash = str(getattr(node, "access_token_hash", "") or "")
        if not stored_hash or getattr(node, "access_token_revoked_at", None) is not None:
            return False
        try:
            supplied_hash = self.token_hash(token)
        except NodeCredentialError:
            return False
        return hmac.compare_digest(stored_hash, supplied_hash)

    def recover(self, node: object) -> str:
        if getattr(node, "access_token_revoked_at", None) is not None:
            raise NodeCredentialRecoveryError("node credential is revoked")
        node_id = self._validate_node_id(str(getattr(node, "node_id", "")))
        version = int(getattr(node, "access_token_version", 0) or 0)
        stored_hash = str(getattr(node, "access_token_hash", "") or "")
        if version > 0:
            token = self.derive(node_id, version).token
        else:
            ciphertext = str(getattr(node, "access_token_legacy_ciphertext", "") or "")
            if not ciphertext:
                raise NodeCredentialRecoveryError("node credential cannot be recovered")
            try:
                token = self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
            except (InvalidToken, UnicodeError, ValueError):
                raise NodeCredentialRecoveryError("legacy node credential cannot be decrypted") from None
        if not stored_hash or not hmac.compare_digest(self.token_hash(token), stored_hash):
            raise NodeCredentialRecoveryError("node credential integrity check failed")
        return token

    def next_material(self, node_id: str, current_version: int = 0) -> NodeCredentialMaterial:
        next_version = max(settings.node_credential.active_version, int(current_version or 0) + 1)
        return self.derive(node_id, next_version)
