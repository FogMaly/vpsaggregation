"""Streaming WebDAV/S3 object transfer with the connector egress guardrails."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Callable, Optional
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx

from app.models.storage_connector import (
    StorageConnectorCredentials,
    StorageConnectorKind,
    StorageConnectorORM,
)
from app.services.storage_connector_probe import (
    StorageConnectorAuthenticationError,
    StorageConnectorConfigurationError,
    StorageConnectorProbe,
    StorageConnectorTimeoutError,
    StorageConnectorUnavailableError,
    StorageConnectorUpstreamError,
    _encoded_path,
    s3_sigv4_headers,
)


READ_SIZE = 1024 * 1024
MAX_OBJECT_KEY_BYTES = 2048
_CONTENT_RANGE_RE = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$", re.IGNORECASE)
_PLACEHOLDER_SUFFIXES = (".example", ".invalid", ".test", ".localhost")


class StorageConnectorDataError(RuntimeError):
    code = "data_transfer_failed"


class StorageConnectorDataConfigurationError(StorageConnectorDataError):
    code = "configuration_error"


class StorageConnectorDataResponseError(StorageConnectorDataError):
    code = "invalid_response"


class StorageConnectorDataIntegrityError(StorageConnectorDataError):
    code = "integrity_failed"


@dataclass(frozen=True)
class StorageTransferEvidence:
    connector_id: str
    kind: str
    operation: str
    bytes_transferred: int
    sha256: str
    duration_ms: int
    resumed_from_bytes: int
    result: str
    evidence_mode: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _secret(credentials: StorageConnectorCredentials, field_name: str) -> str:
    value = getattr(credentials, field_name)
    return value.get_secret_value() if value is not None else ""


def _normalized_digest(value: str) -> str:
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text.removeprefix("sha256:")
    if len(text) != 64 or any(character not in "0123456789abcdef" for character in text):
        raise StorageConnectorDataConfigurationError
    return text


def _safe_object_key(value: str) -> str:
    if not isinstance(value, str):
        raise StorageConnectorDataConfigurationError
    value = value.strip()
    if not value or len(value.encode("utf-8")) > MAX_OBJECT_KEY_BYTES:
        raise StorageConnectorDataConfigurationError
    # Reject encoded paths instead of trying to reason about repeated decoding.
    if value.startswith("/") or "\\" in value or "%" in value:
        raise StorageConnectorDataConfigurationError
    decoded = unquote(value)
    parts = decoded.split("/")
    if any(
        not part
        or part in {".", ".."}
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in part)
        for part in parts
    ):
        raise StorageConnectorDataConfigurationError
    return "/".join(parts)


def connector_object_url(connector: StorageConnectorORM, object_key: str) -> str:
    key = _safe_object_key(object_key)
    parsed = urlsplit(connector.endpoint_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise StorageConnectorDataConfigurationError
    try:
        kind = StorageConnectorKind(connector.kind)
    except ValueError:
        raise StorageConnectorDataConfigurationError from None
    if kind not in {StorageConnectorKind.WEBDAV, StorageConnectorKind.S3}:
        raise StorageConnectorDataConfigurationError
    if connector.base_path:
        _safe_object_key(connector.base_path)
    if kind == StorageConnectorKind.S3:
        if not connector.bucket or "/" in connector.bucket:
            raise StorageConnectorDataConfigurationError
        _safe_object_key(connector.bucket)
    path = _encoded_path(
        parsed.path,
        connector.base_path,
        connector.bucket if kind == StorageConnectorKind.S3 else None,
        key,
    )
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _open_regular_nofollow(path: Path, flags: int, mode: int = 0o600) -> int:
    try:
        descriptor = os.open(
            path,
            flags | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            mode,
        )
    except OSError:
        raise StorageConnectorDataConfigurationError from None
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise StorageConnectorDataConfigurationError
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _regular_size(path: Path) -> int | None:
    try:
        descriptor = _open_regular_nofollow(path, os.O_RDONLY)
    except StorageConnectorDataConfigurationError:
        if not path.exists() and not path.is_symlink():
            return None
        raise
    try:
        return os.fstat(descriptor).st_size
    finally:
        os.close(descriptor)


def _reset_part(path: Path) -> None:
    descriptor = _open_regular_nofollow(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
    )
    try:
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    descriptor = _open_regular_nofollow(path, os.O_RDONLY)
    with os.fdopen(descriptor, "rb") as handle:
        for block in iter(lambda: handle.read(READ_SIZE), b""):
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class StorageConnectorDataExecutor:
    """Execute connector object operations without weakening probe SSRF policy."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver=None,
        environment: str | None = None,
        now: Callable[[], datetime] | None = None,
        evidence_mode: str = "local",
    ) -> None:
        normalized_mode = evidence_mode.strip().lower()
        if normalized_mode not in {"real", "local", "mock"}:
            raise StorageConnectorDataConfigurationError
        # Production evidence must use httpx's real network stack and the real
        # system resolver.  Accepting any injected transport/resolver would let
        # a deterministic test double be mislabeled as a remote NAS/S3 result.
        if normalized_mode == "real" and (transport is not None or resolver is not None):
            raise StorageConnectorDataConfigurationError
        self.timeout_seconds = timeout_seconds
        self.transport = transport
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.evidence_mode = normalized_mode
        self.guard = StorageConnectorProbe(
            timeout_seconds=timeout_seconds,
            transport=transport,
            resolver=resolver,
            environment=environment,
            now=self.now,
        )

    async def put(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
        object_key: str,
        source_path: Path,
    ) -> StorageTransferEvidence:
        self._validate_connector(connector)
        source = source_path.resolve(strict=True)
        if not source.is_file():
            raise StorageConnectorDataConfigurationError
        size_bytes, digest = _hash_file(source)
        url = connector_object_url(connector, object_key)
        headers = self._operation_headers(
            connector,
            credentials,
            method="PUT",
            url=url,
            payload_hash=digest,
        )
        headers["Content-Length"] = str(size_bytes)
        streamed_digest = hashlib.sha256()
        streamed_size = 0

        async def body() -> AsyncIterator[bytes]:
            nonlocal streamed_size
            with source.open("rb") as handle:
                while True:
                    block = handle.read(READ_SIZE)
                    if not block:
                        break
                    streamed_digest.update(block)
                    streamed_size += len(block)
                    yield block

        started = time.monotonic()
        await self._send_without_body(
            connector,
            "PUT",
            url,
            headers=headers,
            content=body(),
            expected_statuses={200, 201, 204},
        )
        if streamed_size != size_bytes or streamed_digest.hexdigest() != digest:
            raise StorageConnectorDataIntegrityError
        return self._evidence(
            connector,
            operation="put",
            bytes_transferred=size_bytes,
            digest=digest,
            started=started,
        )

    async def get(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
        object_key: str,
        destination_path: Path,
        *,
        expected_size: int,
        expected_sha256: str,
        resume: bool = True,
    ) -> StorageTransferEvidence:
        self._validate_connector(connector)
        if isinstance(expected_size, bool) or expected_size < 0:
            raise StorageConnectorDataConfigurationError
        expected_digest = _normalized_digest(expected_sha256)
        destination = destination_path.parent.resolve() / destination_path.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_name(f"{destination.name}.part")
        if destination.is_symlink():
            raise StorageConnectorDataConfigurationError
        part_size = _regular_size(part)
        resumed_from = part_size if resume and part_size is not None else 0
        if resumed_from > expected_size:
            resumed_from = 0
        if not resume or resumed_from == 0:
            _reset_part(part)

        if resumed_from == expected_size:
            size_bytes, digest = _hash_file(part)
            if size_bytes == expected_size and digest == expected_digest:
                os.replace(part, destination)
                _fsync_directory(destination.parent)
                return StorageTransferEvidence(
                    connector_id=connector.connector_id,
                    kind=connector.kind,
                    operation="get",
                    bytes_transferred=0,
                    sha256=f"sha256:{digest}",
                    duration_ms=1,
                    resumed_from_bytes=resumed_from,
                    result="success",
                    evidence_mode=self.evidence_mode,
                )
            resumed_from = 0
            _reset_part(part)

        url = connector_object_url(connector, object_key)
        started = time.monotonic()
        offset = resumed_from
        # A server that ignores Range is retried once from byte zero. No bytes
        # from that response are written, preventing duplicated content.
        for attempt in range(2):
            headers = self._operation_headers(
                connector,
                credentials,
                method="GET",
                url=url,
                payload_hash=hashlib.sha256(b"").hexdigest(),
            )
            if offset:
                headers["Range"] = f"bytes={offset}-"
            action = await self._stream_get(
                connector,
                url,
                headers=headers,
                part_path=part,
                offset=offset,
                expected_size=expected_size,
            )
            if action == "restart" and attempt == 0:
                offset = 0
                resumed_from = 0
                _reset_part(part)
                continue
            if action == "restart":
                raise StorageConnectorDataResponseError
            break

        size_bytes, digest = _hash_file(part)
        if size_bytes != expected_size or digest != expected_digest:
            try:
                part.unlink()
            except FileNotFoundError:
                pass
            raise StorageConnectorDataIntegrityError
        os.replace(part, destination)
        _fsync_directory(destination.parent)
        return self._evidence(
            connector,
            operation="get",
            bytes_transferred=expected_size - resumed_from,
            digest=digest,
            started=started,
            resumed_from=resumed_from,
        )

    async def delete(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
        object_key: str,
        *,
        require_existing: bool = False,
        verify_missing: bool = False,
    ) -> None:
        self._validate_connector(connector)
        url = connector_object_url(connector, object_key)
        headers = self._operation_headers(
            connector,
            credentials,
            method="DELETE",
            url=url,
            payload_hash=hashlib.sha256(b"").hexdigest(),
        )
        await self._send_without_body(
            connector,
            "DELETE",
            url,
            headers=headers,
            content=None,
            expected_statuses=(
                {200, 202, 204}
                if require_existing
                else {200, 202, 204, 404}
            ),
        )
        if verify_missing:
            await self._require_object_missing(
                connector,
                credentials,
                object_key,
            )

    def _validate_connector(self, connector: StorageConnectorORM) -> None:
        if not connector.enabled:
            raise StorageConnectorDataConfigurationError
        try:
            kind = StorageConnectorKind(connector.kind)
        except ValueError:
            raise StorageConnectorDataConfigurationError from None
        if kind not in {StorageConnectorKind.WEBDAV, StorageConnectorKind.S3}:
            raise StorageConnectorDataConfigurationError
        if self.evidence_mode != "real":
            return
        parsed = urlsplit(connector.endpoint_url)
        # --real is an evidence claim, not merely a connectivity mode.  It is
        # fail-closed unless the remote hop is authenticated TLS regardless of
        # the process-wide CP_ENVIRONMENT setting.
        if parsed.scheme != "https" or connector.verify_tls is not True:
            raise StorageConnectorDataConfigurationError
        hostname = (parsed.hostname or "").rstrip(".").lower()
        if (
            not hostname
            or hostname == "localhost"
            or hostname.endswith(_PLACEHOLDER_SUFFIXES)
        ):
            raise StorageConnectorDataConfigurationError
        try:
            import ipaddress

            address = ipaddress.ip_address(hostname)
        except ValueError:
            return
        if address.is_loopback or address.is_unspecified:
            raise StorageConnectorDataConfigurationError

    def _operation_headers(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
        *,
        method: str,
        url: str,
        payload_hash: str,
    ) -> dict[str, str]:
        kind = StorageConnectorKind(connector.kind)
        if kind == StorageConnectorKind.S3:
            access_key_id = _secret(credentials, "access_key_id")
            secret_access_key = _secret(credentials, "secret_access_key")
            if not access_key_id or not secret_access_key or not connector.bucket:
                raise StorageConnectorConfigurationError
            return s3_sigv4_headers(
                url=url,
                region=connector.region or "us-east-1",
                access_key_id=access_key_id,
                secret_access_key=secret_access_key,
                session_token=_secret(credentials, "session_token"),
                now=self.now(),
                method=method,
                payload_hash=payload_hash,
            )

        bearer = _secret(credentials, "bearer_token")
        if bearer:
            return {"Authorization": f"Bearer {bearer}"}
        username = credentials.username or ""
        password = _secret(credentials, "password")
        if username or password:
            if not username or not password:
                raise StorageConnectorConfigurationError
            encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            return {"Authorization": f"Basic {encoded}"}
        return {}

    async def _client_and_target(self, connector: StorageConnectorORM, url: str):
        target = await self.guard._pin_target(connector, url)
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout_seconds),
            verify=connector.verify_tls,
            follow_redirects=False,
            trust_env=False,
            transport=self.transport,
        )
        return client, target

    async def prepare_request(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
        *,
        method: str,
        url: str,
        payload_hash: str = "UNSIGNED-PAYLOAD",
    ):
        """Return ``(client, pinned_target, auth_headers)`` using connector guardrails."""
        headers = self._operation_headers(
            connector,
            credentials,
            method=method,
            url=url,
            payload_hash=payload_hash,
        )
        client, target = await self._client_and_target(connector, url)
        return client, target, headers

    async def _send_without_body(
        self,
        connector: StorageConnectorORM,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        content,
        expected_statuses: set[int],
    ) -> None:
        client, target = await self._client_and_target(connector, url)
        request_headers = {
            "Accept": "*/*",
            "User-Agent": "vpsaggregation-control-plane/storage-data-v1",
            **headers,
        }
        request_headers.setdefault("Host", target.host_header)
        try:
            async with client:
                async with client.stream(
                    method,
                    target.url,
                    headers=request_headers,
                    content=content,
                    extensions={"sni_hostname": target.sni_hostname},
                ) as response:
                    self._validate_status(response, expected_statuses)
        except httpx.TimeoutException:
            raise StorageConnectorTimeoutError from None
        except httpx.RequestError:
            raise StorageConnectorUnavailableError from None

    async def _stream_get(
        self,
        connector: StorageConnectorORM,
        url: str,
        *,
        headers: dict[str, str],
        part_path: Path,
        offset: int,
        expected_size: int,
    ) -> str:
        client, target = await self._client_and_target(connector, url)
        request_headers = {
            "Accept": "application/octet-stream",
            "Accept-Encoding": "identity",
            "User-Agent": "vpsaggregation-control-plane/storage-data-v1",
            **headers,
        }
        request_headers.setdefault("Host", target.host_header)
        try:
            async with client:
                async with client.stream(
                    "GET",
                    target.url,
                    headers=request_headers,
                    extensions={"sni_hostname": target.sni_hostname},
                ) as response:
                    if response.is_redirect:
                        raise StorageConnectorUpstreamError
                    if response.status_code in {401, 403}:
                        raise StorageConnectorAuthenticationError
                    if offset and response.status_code == 200:
                        return "restart"
                    expected_status = 206 if offset else 200
                    if response.status_code != expected_status:
                        raise StorageConnectorUpstreamError
                    if response.headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
                        raise StorageConnectorDataResponseError
                    declared = response.headers.get("content-length")
                    if declared is None or not declared.isascii() or not declared.isdigit():
                        raise StorageConnectorDataResponseError
                    remaining = expected_size - offset
                    if int(declared) != remaining:
                        raise StorageConnectorDataResponseError
                    if offset:
                        match = _CONTENT_RANGE_RE.fullmatch(
                            (response.headers.get("content-range") or "").strip()
                        )
                        if not match:
                            raise StorageConnectorDataResponseError
                        start, end, total = (int(value) for value in match.groups())
                        if start != offset or end != expected_size - 1 or total != expected_size:
                            raise StorageConnectorDataResponseError

                    received = 0
                    flags = os.O_WRONLY | os.O_CREAT
                    flags |= os.O_APPEND if offset else os.O_TRUNC
                    descriptor = _open_regular_nofollow(part_path, flags)
                    if os.fstat(descriptor).st_size != offset:
                        os.close(descriptor)
                        raise StorageConnectorDataResponseError
                    os.fchmod(descriptor, 0o600)
                    with os.fdopen(descriptor, "ab" if offset else "wb") as handle:
                        async for block in response.aiter_bytes():
                            if received + len(block) > remaining:
                                raise StorageConnectorDataResponseError
                            handle.write(block)
                            received += len(block)
                        handle.flush()
                        os.fsync(handle.fileno())
                    if received != remaining:
                        raise StorageConnectorDataResponseError
                    return "complete"
        except httpx.TimeoutException:
            raise StorageConnectorTimeoutError from None
        except httpx.RequestError:
            raise StorageConnectorUnavailableError from None

    async def _require_object_missing(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
        object_key: str,
    ) -> None:
        """Read back a DELETE without accepting permission denial as absence."""
        url = connector_object_url(connector, object_key)
        headers = self._operation_headers(
            connector,
            credentials,
            method="HEAD",
            url=url,
            payload_hash=hashlib.sha256(b"").hexdigest(),
        )
        client, target = await self._client_and_target(connector, url)
        request_headers = {
            "Accept": "*/*",
            "User-Agent": "vpsaggregation-control-plane/storage-data-v1",
            **headers,
        }
        request_headers.setdefault("Host", target.host_header)
        try:
            async with client:
                async with client.stream(
                    "HEAD",
                    target.url,
                    headers=request_headers,
                    extensions={"sni_hostname": target.sni_hostname},
                ) as response:
                    if response.is_redirect:
                        raise StorageConnectorUpstreamError
                    if response.status_code in {401, 403}:
                        raise StorageConnectorAuthenticationError
                    if response.status_code == 404:
                        return
                    if 200 <= response.status_code < 300:
                        raise StorageConnectorDataResponseError
                    raise StorageConnectorUpstreamError
        except httpx.TimeoutException:
            raise StorageConnectorTimeoutError from None
        except httpx.RequestError:
            raise StorageConnectorUnavailableError from None

    @staticmethod
    def _validate_status(response: httpx.Response, expected_statuses: set[int]) -> None:
        if response.is_redirect:
            raise StorageConnectorUpstreamError
        if response.status_code in {401, 403}:
            raise StorageConnectorAuthenticationError
        if response.status_code not in expected_statuses:
            raise StorageConnectorUpstreamError

    def _evidence(
        self,
        connector: StorageConnectorORM,
        *,
        operation: str,
        bytes_transferred: int,
        digest: str,
        started: float,
        resumed_from: int = 0,
    ) -> StorageTransferEvidence:
        return StorageTransferEvidence(
            connector_id=connector.connector_id,
            kind=connector.kind,
            operation=operation,
            bytes_transferred=bytes_transferred,
            sha256=f"sha256:{digest}",
            duration_ms=max(1, int((time.monotonic() - started) * 1000)),
            resumed_from_bytes=resumed_from,
            result="success",
            evidence_mode=self.evidence_mode,
        )
