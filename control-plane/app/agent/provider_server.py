"""
Minimal provider-side HTTP Range file server.

The broker decides which provider should serve a file. This data-plane agent only
serves local files by content hash and supports standard HTTP Range requests.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import ssl
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote, urlparse

from app.agent.data_endpoint_policy import is_reverse_relay_endpoint, is_safe_provider_bind_host
from app.agent.tailscale_localapi import (
    TailscaleLocalAPIClient,
    TailscaleLocalStatus,
)
from app.agent.transfer_auth import (
    ExpiredTransferToken,
    InvalidTransferToken,
    TransferTokenError,
    verify_transfer_token,
    verify_upload_token,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18080
MIB = 1024 * 1024
DEFAULT_CHUNK_SIZE = 4 * MIB
PREFERRED_MAX_CHUNK_SIZE = 32 * MIB
MAX_CHUNK_SIZE = 256 * MIB
TARGET_CHUNK_COUNT = 32
MAX_CATALOG_CHUNKS = 4096
HASH_READ_SIZE = 4 * MIB
MAX_HEADSCALE_PEER_ID = (1 << 63) - 1
_HEADSCALE_PEER_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")
DEFAULT_SOCKET_TIMEOUT_SECONDS = 10.0
MIN_SOCKET_TIMEOUT_SECONDS = 1.0
MAX_SOCKET_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_CONCURRENT_REQUESTS = 64
MIN_MAX_CONCURRENT_REQUESTS = 1
MAX_MAX_CONCURRENT_REQUESTS = 256
DEFAULT_REQUEST_QUEUE_SIZE = 64
# HTTP/1.1 persistent connections let a consumer reuse one TCP+TLS session for
# many adaptive range requests instead of re-running slow start per segment.
# Each request is still authorized independently; the cap only bounds how long
# one accepted socket may keep its worker slot.
MAX_KEEPALIVE_REQUESTS = 256
TRANSPORT_MODE_OVERLAY = "overlay"
TRANSPORT_MODE_TOKEN_TLS_GATEWAY = "token_tls_gateway"
TRANSPORT_MODES = frozenset(
    {TRANSPORT_MODE_OVERLAY, TRANSPORT_MODE_TOKEN_TLS_GATEWAY}
)


def _validated_transport_mode(value: object) -> str:
    if not isinstance(value, str) or value not in TRANSPORT_MODES:
        raise ValueError(
            "transport_mode must be overlay or token_tls_gateway"
        )
    return value


def _validated_socket_timeout(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not MIN_SOCKET_TIMEOUT_SECONDS <= value <= MAX_SOCKET_TIMEOUT_SECONDS
    ):
        raise ValueError(
            "socket_timeout_seconds must be between 1 and 60 seconds"
        )
    return float(value)


def _validated_max_concurrent_requests(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not MIN_MAX_CONCURRENT_REQUESTS
        <= value
        <= MAX_MAX_CONCURRENT_REQUESTS
    ):
        raise ValueError("max_concurrent_requests must be between 1 and 256")
    return value


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """HTTP server with finite sockets, backlog, and Handler concurrency.

    A semaphore is acquired synchronously in the accept loop before a request
    thread is created. An overloaded connection is closed without invoking the
    Handler, so slow clients cannot create an unbounded number of threads.
    """

    daemon_threads = True
    block_on_close = False
    request_queue_size = DEFAULT_REQUEST_QUEUE_SIZE

    def __init__(
        self,
        server_address,
        RequestHandlerClass,
        bind_and_activate: bool = True,
        *,
        socket_timeout_seconds: float = DEFAULT_SOCKET_TIMEOUT_SECONDS,
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
    ) -> None:
        self.socket_timeout_seconds = _validated_socket_timeout(
            socket_timeout_seconds
        )
        self.max_concurrent_requests = _validated_max_concurrent_requests(
            max_concurrent_requests
        )
        self._request_slots = threading.BoundedSemaphore(
            self.max_concurrent_requests
        )
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def get_request(self):
        request, client_address = super().get_request()
        try:
            # Python socket timeouts apply to both reads and writes. Set it in
            # the accept loop, before a Handler thread or buffered file object
            # exists, so partial headers and non-reading clients are bounded.
            request.settimeout(self.socket_timeout_seconds)
        except BaseException:
            request.close()
            raise
        return request, client_address

    def process_request(self, request, client_address) -> None:
        if not self._request_slots.acquire(blocking=False):
            # Never queue accepted work in user space and never enter the
            # authentication/file Handler when all bounded workers are busy.
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            # Thread creation can fail under resource pressure. In that case
            # no worker exists to close the socket or return the slot.
            self._request_slots.release()
            self.shutdown_request(request)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            # Includes normal responses, parsing/socket timeouts, Handler
            # exceptions, and failures inside handle_error/shutdown_request.
            self._request_slots.release()


@dataclass(frozen=True)
class FileRecord:
    content_hash: str
    path: Path
    size_bytes: int
    file_name: str
    mime_type: str
    chunk_size: int
    chunk_hashes: tuple[str, ...]
    device_id: int
    inode: int
    ctime_ns: int


class FileCatalog:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._lock = threading.RLock()
        self.records: dict[str, FileRecord] = {}

    def refresh(self) -> None:
        records: dict[str, FileRecord] = {}
        with self._lock:
            snapshot_records = dict(self.records)
        previous_by_path = {
            record.path: record
            for record in snapshot_records.values()
        }
        if not self.root.exists():
            self.root.mkdir(parents=True, exist_ok=True)
        # Reap abandoned multi-node upload chunk sessions (>24h) even on idle VPSes.
        uploads_dir = self.root / ".fognas_uploads"
        if uploads_dir.is_dir() and not uploads_dir.is_symlink():
            cutoff = time.time() - _UPLOAD_SESSION_TTL_SECONDS
            try:
                for child in list(uploads_dir.iterdir()):
                    try:
                        if child.is_dir() and not child.is_symlink() and child.stat().st_mtime < cutoff:
                            shutil.rmtree(child, ignore_errors=True)
                    except OSError:
                        pass
            except OSError:
                pass
        for path in self.root.rglob("*"):
            # A provider directory is an explicit export boundary.  Do not
            # follow symlinks (including a symlink swapped in after startup)
            # when building the catalog.
            if ".fognas_uploads" in path.parts:
                continue
            if path.parent == self.root / ".fognas_replicas" and not path.is_symlink():
                try:
                    if path.is_file() and path.stat().st_mtime < time.time() - _UPLOAD_SESSION_TTL_SECONDS:
                        path.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue
                if path.name.startswith(".assembling-"):
                    continue
            if path.is_symlink() or not path.is_file():
                continue
            try:
                resolved = path.resolve(strict=True)
                resolved.relative_to(self.root)
            except (OSError, ValueError):
                continue
            try:
                descriptor, metadata = _open_regular_nofollow(resolved)
            except OSError:
                continue
            previous = previous_by_path.get(resolved)
            if previous is not None and _record_matches_metadata(previous, metadata):
                # Catalog refresh runs periodically.  Reuse a record only when
                # the exact path and the kernel's file-version identity still
                # match; serving performs the same read-back before exposing
                # bytes, so a later replacement remains fail-closed.
                os.close(descriptor)
                records[previous.content_hash] = previous
                continue
            try:
                with os.fdopen(descriptor, "rb") as handle:
                    chunk_size = catalog_chunk_size(metadata.st_size)
                    content_hash, chunk_hashes = hash_stream_with_chunks(
                        handle,
                        chunk_size=chunk_size,
                        collect_chunks=(
                            max(1, (metadata.st_size + chunk_size - 1) // chunk_size)
                            <= MAX_CATALOG_CHUNKS
                        ),
                    )
                    final_metadata = os.fstat(handle.fileno())
            except OSError:
                continue
            if not _same_file_version(metadata, final_metadata):
                # The file changed while its content hash was being built.  A
                # later refresh can publish the stable version; never bind a
                # hash to bytes from two different versions of a file.
                continue
            records[content_hash] = FileRecord(
                content_hash=content_hash,
                path=resolved,
                size_bytes=final_metadata.st_size,
                file_name=path.name,
                mime_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                chunk_size=chunk_size,
                chunk_hashes=chunk_hashes,
                device_id=final_metadata.st_dev,
                inode=final_metadata.st_ino,
                ctime_ns=final_metadata.st_ctime_ns,
            )
        with self._lock:
            # Preserve replicas registered concurrently while refresh() was scanning.
            for content_hash, live_record in self.records.items():
                if content_hash not in records and content_hash not in snapshot_records:
                    records[content_hash] = live_record
                elif content_hash in records and live_record.file_name != records[content_hash].file_name:
                    # Keep original human filename registered during assembly instead of sha256_...
                    existing_rec = records[content_hash]
                    if (
                        existing_rec.path == live_record.path
                        and existing_rec.inode == live_record.inode
                        and existing_rec.size_bytes == live_record.size_bytes
                    ):
                        records[content_hash] = live_record
            self.records = records

    def get(self, content_hash: str) -> Optional[FileRecord]:
        with self._lock:
            return self.records.get(normalize_hash(content_hash))

    def register_replica(
        self,
        file_path: Path,
        *,
        content_hash: str,
        file_name: str,
        precomputed_chunk_size: Optional[int] = None,
        precomputed_chunk_hashes: Optional[tuple[str, ...]] = None,
        expected_size: Optional[int] = None,
    ) -> FileRecord:
        resolved = file_path.resolve(strict=True)
        resolved.relative_to(self.root)
        descriptor, metadata = _open_regular_nofollow(resolved)
        norm_expected = normalize_hash(content_hash)
        if (
            precomputed_chunk_size is not None
            and precomputed_chunk_hashes is not None
            and expected_size is not None
            and metadata.st_size == expected_size
        ):
            os.close(descriptor)
            actual_hash = norm_expected
            chunk_size = precomputed_chunk_size
            chunk_hashes = precomputed_chunk_hashes
            final_metadata = metadata
        else:
            try:
                with os.fdopen(descriptor, "rb") as handle:
                    chunk_size = catalog_chunk_size(metadata.st_size)
                    actual_hash, chunk_hashes = hash_stream_with_chunks(
                        handle,
                        chunk_size=chunk_size,
                        collect_chunks=(
                            max(1, (metadata.st_size + chunk_size - 1) // chunk_size)
                            <= MAX_CATALOG_CHUNKS
                        ),
                    )
                    final_metadata = os.fstat(handle.fileno())
            except Exception:
                raise
            if actual_hash != norm_expected:
                raise ValueError(f"replica hash mismatch: expected {norm_expected}, got {actual_hash}")
        safe_name = str(file_name or resolved.name).replace("\\", "/").rsplit("/", 1)[-1].strip() or resolved.name
        record = FileRecord(
            content_hash=actual_hash,
            path=resolved,
            size_bytes=final_metadata.st_size,
            file_name=safe_name,
            mime_type=mimetypes.guess_type(safe_name)[0] or "application/octet-stream",
            chunk_size=chunk_size,
            chunk_hashes=chunk_hashes,
            device_id=final_metadata.st_dev,
            inode=final_metadata.st_ino,
            ctime_ns=final_metadata.st_ctime_ns,
        )
        with self._lock:
            self.records[actual_hash] = record
        return record

    def remove_replica(self, content_hash: str) -> bool:
        norm = normalize_hash(content_hash)
        with self._lock:
            record = self.records.get(norm)
            if record is None or ".fognas_replicas" not in record.path.parts:
                return False
            self.records.pop(norm, None)
        try:
            record.path.unlink(missing_ok=True)
        except OSError:
            pass
        return True

    def manifests(self, created_by: str = "provider-agent") -> list[dict]:
        with self._lock:
            snapshot = list(self.records.values())
        return [
            {
                "content_hash": record.content_hash,
                "size_bytes": record.size_bytes,
                "file_name": record.file_name,
                "mime_type": record.mime_type,
                "chunk_size": record.chunk_size,
                "chunk_hashes_json": (
                    json.dumps(record.chunk_hashes, ensure_ascii=True, separators=(",", ":"))
                    if record.chunk_hashes
                    else None
                ),
                "created_by": created_by,
            }
            for record in sorted(snapshot, key=lambda item: item.file_name)
        ]


class PublicationCatalog(FileCatalog):
    """Combine the existing read-only export with a private verified cache."""

    def __init__(self, root: Path, publication_root: Path):
        super().__init__(root)
        self.exports = FileCatalog(root)
        self.publications = FileCatalog(publication_root)

    def refresh(self) -> None:
        self.exports.refresh()
        self.publications.refresh()
        self.records = {**self.publications.records, **self.exports.records}


def normalize_hash(value: str) -> str:
    value = unquote(value).strip()
    if value.startswith("sha256:"):
        return value
    if len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value):
        return f"sha256:{value.lower()}"
    return value


def _transfer_token_rejection_code(error: BaseException) -> str:
    """Return a bounded reason without reflecting token material or scopes."""
    if isinstance(error, ExpiredTransferToken):
        return "expired"
    if not isinstance(error, InvalidTransferToken):
        return "invalid"
    message = str(error)
    fixed = {
        "invalid transfer token signature": "signature",
        "transfer token is missing required claims": "claims_missing",
        "transfer token contains unsupported claims": "claims_unsupported",
        "invalid transfer token issued-at time": "issued_at",
        "invalid transfer token expiry": "expiry",
        "invalid transfer token lifetime": "lifetime",
        "transfer token issued-at time is in the future": "issued_in_future",
    }
    if message in fixed:
        return fixed[message]
    for name in (
        "provider_id",
        "consumer_id",
        "content_hash",
        "plan_id",
        "overlay_provider",
        "provider_peer_id",
        "consumer_peer_id",
    ):
        if message == f"transfer token {name} scope mismatch":
            return f"scope_{name}"
    return "invalid"


def _open_regular_nofollow(path: Path) -> tuple[int, os.stat_result]:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("provider catalog entries must be regular files")
        return descriptor, metadata
    except Exception:
        os.close(descriptor)
        raise


def _same_file_version(left: os.stat_result, right: os.stat_result) -> bool:
    return (
        left.st_dev == right.st_dev
        and left.st_ino == right.st_ino
        and left.st_size == right.st_size
        and left.st_ctime_ns == right.st_ctime_ns
    )


def _record_matches_metadata(record: FileRecord, metadata: os.stat_result) -> bool:
    return (
        record.device_id == metadata.st_dev
        and record.inode == metadata.st_ino
        and record.size_bytes == metadata.st_size
        and record.ctime_ns == metadata.st_ctime_ns
    )


def _open_record(record: FileRecord):
    """Open the exact regular-file version that was catalogued.

    ``O_NOFOLLOW`` closes the leaf-symlink race, while the device/inode/ctime
    read-back prevents a path swapped after refresh from exposing unrelated
    bytes under an already-authorized content hash.
    """
    descriptor, metadata = _open_regular_nofollow(record.path)
    expected = (
        record.device_id,
        record.inode,
        record.size_bytes,
        record.ctime_ns,
    )
    observed = (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_ctime_ns,
    )
    if observed != expected:
        os.close(descriptor)
        raise OSError("provider catalog entry changed; refresh required")
    return os.fdopen(descriptor, "rb")


def catalog_chunk_size(size_bytes: int) -> int:
    if size_bytes <= 8 * MIB:
        return max(size_bytes, 1)
    ideal = (size_bytes + TARGET_CHUNK_COUNT - 1) // TARGET_CHUNK_COUNT
    preferred = min(
        max(ideal, DEFAULT_CHUNK_SIZE),
        PREFERRED_MAX_CHUNK_SIZE,
    )
    catalog_floor = (size_bytes + MAX_CATALOG_CHUNKS - 1) // MAX_CATALOG_CHUNKS
    bounded = min(max(preferred, catalog_floor), MAX_CHUNK_SIZE)
    return max(MIB, ((bounded + MIB - 1) // MIB) * MIB)


def hash_stream_with_chunks(
    handle,
    *,
    chunk_size: int,
    collect_chunks: bool,
) -> tuple[str, tuple[str, ...]]:
    digest = hashlib.sha256()
    chunk_hashes: list[str] = []
    chunk_digest = hashlib.sha256()
    chunk_bytes = 0
    saw_data = False
    while True:
        read_size = (
            min(HASH_READ_SIZE, chunk_size - chunk_bytes)
            if collect_chunks
            else HASH_READ_SIZE
        )
        block = handle.read(read_size)
        if not block:
            break
        saw_data = True
        digest.update(block)
        if collect_chunks:
            chunk_digest.update(block)
            chunk_bytes += len(block)
            if chunk_bytes == chunk_size:
                chunk_hashes.append(chunk_digest.hexdigest())
                chunk_digest = hashlib.sha256()
                chunk_bytes = 0
    if collect_chunks:
        if chunk_bytes:
            chunk_hashes.append(chunk_digest.hexdigest())
        elif not saw_data:
            chunk_hashes.append(hashlib.sha256(b"").hexdigest())
    return f"sha256:{digest.hexdigest()}", tuple(chunk_hashes)


def hash_stream(handle) -> str:
    content_hash, _chunk_hashes = hash_stream_with_chunks(
        handle,
        chunk_size=1024 * 1024,
        collect_chunks=False,
    )
    return content_hash


def hash_file(path: Path) -> str:
    descriptor, _metadata = _open_regular_nofollow(path)
    with os.fdopen(descriptor, "rb") as handle:
        return hash_stream(handle)


def _content_disposition(file_name: str) -> str:
    # Never put a Unix file name directly into a response header.  RFC 5987
    # encoding keeps control characters and quotes out of the header block.
    encoded = quote(file_name, safe="", encoding="utf-8", errors="strict")
    return f"attachment; filename=\"download\"; filename*=UTF-8''{encoded}"


def parse_range(header_value: Optional[str], size_bytes: int) -> tuple[int, int, bool]:
    if size_bytes < 0:
        raise ValueError("Invalid resource size")
    if not header_value:
        return 0, max(size_bytes - 1, 0), False
    if size_bytes == 0:
        raise ValueError("Range not satisfiable")
    unit, separator, spec = header_value.partition("=")
    if not separator or unit.strip().lower() != "bytes":
        raise ValueError("Only bytes ranges are supported")
    spec = spec.strip()
    if "," in spec:
        raise ValueError("Multiple ranges are not supported")
    if spec.count("-") != 1:
        raise ValueError("Invalid range")
    start_raw, end_raw = spec.split("-", 1)
    if not start_raw and not end_raw:
        raise ValueError("Invalid range")
    if (start_raw and not start_raw.isascii()) or (end_raw and not end_raw.isascii()):
        raise ValueError("Invalid range")
    if (start_raw and not start_raw.isdigit()) or (end_raw and not end_raw.isdigit()):
        raise ValueError("Invalid range")
    if not start_raw:
        suffix_len = int(end_raw)
        if suffix_len <= 0:
            raise ValueError("Invalid suffix range")
        start = max(size_bytes - suffix_len, 0)
        end = size_bytes - 1
    else:
        start = int(start_raw)
        end = int(end_raw) if end_raw else size_bytes - 1
    if end < start or start >= size_bytes:
        raise ValueError("Range not satisfiable")
    return start, min(end, size_bytes - 1), True


def _canonical_peer_id(value: object) -> Optional[str]:
    if (
        not isinstance(value, str)
        or not _HEADSCALE_PEER_ID_RE.fullmatch(value)
        or int(value) > MAX_HEADSCALE_PEER_ID
    ):
        return None
    return value


def _literal_ip(value: object) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    if not isinstance(value, str) or not value or value != value.strip() or "%" in value:
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if address.is_unspecified or address.is_multicast or address.is_link_local:
        return None
    return address


def _verified_local_status(
    localapi_client: TailscaleLocalAPIClient,
    expected_self_peer_id: str,
) -> TailscaleLocalStatus:
    """Read back the exact local identity without trusting an injected client.

    The production LocalAPI implementation already validates these fields.  A
    second small check here keeps the Provider boundary fail-closed when a test
    double or a future client implementation is supplied.
    """
    status = localapi_client.status(expected_self_peer_id=expected_self_peer_id)
    if (
        getattr(status, "backend_state", None) != "Running"
        or _canonical_peer_id(getattr(status, "self_peer_id", None))
        != expected_self_peer_id
    ):
        raise ValueError("LocalAPI status does not match the configured Provider identity")
    raw_addresses = getattr(status, "addresses", None)
    if not isinstance(raw_addresses, tuple) or not raw_addresses:
        raise ValueError("LocalAPI status did not return Provider addresses")
    addresses = tuple(_literal_ip(value) for value in raw_addresses)
    if any(address is None for address in addresses) or len(set(addresses)) != len(addresses):
        raise ValueError("LocalAPI status returned invalid Provider addresses")
    return status


def _status_owns_listener(status: TailscaleLocalStatus, listener: object) -> bool:
    listener_address = _literal_ip(listener)
    if listener_address is None:
        return False
    return any(
        address == listener_address
        for address in (_literal_ip(value) for value in status.addresses)
    )


_UPLOAD_ID_RE = re.compile(r"^upl_[0-9a-f]{20}$")
_SHA256_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_UPLOAD_CHUNK_PATH_RE = re.compile(r"^/agent/uploads/(upl_[0-9a-f]{20})/chunks/([0-9]+)$")
_UPLOAD_ASSEMBLE_PATH_RE = re.compile(r"^/agent/uploads/(upl_[0-9a-f]{20})/assemble$")
_UPLOAD_SESSION_PATH_RE = re.compile(r"^/agent/uploads/(upl_[0-9a-f]{20})$")
_UPLOAD_REPLICA_PATH_RE = re.compile(r"^/agent/uploads/replicas/(.+)$")
_MAX_UPLOAD_CHUNK_BYTES = 64 * MIB
_UPLOAD_SESSION_TTL_SECONDS = 24 * 3600


class _ProviderUploadError(ValueError):
    def __init__(self, message: str, *, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.status = status


class _ProviderUploadManager:
    """Isolated multi-node chunk receiver, peer-sync assembler, and replica reaper."""

    def __init__(self, catalog: FileCatalog) -> None:
        self.catalog = catalog
        self.replica_catalog = catalog.publications if isinstance(catalog, PublicationCatalog) else catalog
        self.uploads_root = self.replica_catalog.root / ".fognas_uploads"
        self.replicas_root = self.replica_catalog.root / ".fognas_replicas"
        self._lock = threading.RLock()

    def available(self) -> bool:
        for path in (self.uploads_root, self.replicas_root):
            try:
                path.mkdir(mode=0o700, exist_ok=True)
            except OSError:
                return False
            if path.is_symlink() or not os.access(path, os.W_OK):
                return False
        return True

    @staticmethod
    def _min_free_bytes() -> int:
        raw = os.environ.get("VPSAGG_UPLOAD_MIN_FREE_BYTES", "").strip()
        if raw.isdigit():
            return int(raw)
        return 2 * 1024 * 1024 * 1024  # 2 GiB default safety reserve per Provider

    def _check_disk_headroom(self, needed_bytes: int) -> None:
        self.uploads_root.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.uploads_root).free
        if free - needed_bytes < self._min_free_bytes():
            raise _ProviderUploadError(
                "Provider disk headroom insufficient for upload",
                status=HTTPStatus.INSUFFICIENT_STORAGE,
            )

    def _session_dir(self, upload_id: str) -> Path:
        if not _UPLOAD_ID_RE.fullmatch(upload_id):
            raise _ProviderUploadError("Invalid upload_id", status=HTTPStatus.NOT_FOUND)
        return self.uploads_root / upload_id

    def _chunk_path(self, upload_id: str, chunk_index: int) -> Path:
        if chunk_index < 0 or chunk_index >= MAX_CATALOG_CHUNKS * 4:
            raise _ProviderUploadError("Invalid chunk_index", status=HTTPStatus.UNPROCESSABLE_ENTITY)
        return self._session_dir(upload_id) / "chunks" / f"{chunk_index}.part"

    def reap_expired(self) -> None:
        if not self.uploads_root.is_dir():
            return
        cutoff = time.time() - _UPLOAD_SESSION_TTL_SECONDS
        for child in list(self.uploads_root.iterdir()):
            if not child.is_dir():
                continue
            try:
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                pass

    def write_chunk(
        self,
        upload_id: str,
        chunk_index: int,
        data: bytes,
        *,
        expected_sha256: Optional[str] = None,
    ) -> dict:
        if len(data) <= 0 or len(data) > _MAX_UPLOAD_CHUNK_BYTES:
            raise _ProviderUploadError("Invalid chunk payload size", status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        actual = hashlib.sha256(data).hexdigest()
        if expected_sha256:
            norm = expected_sha256.strip().lower()
            if norm.startswith("sha256:"):
                norm = norm.split(":", 1)[1]
            if not hmac.compare_digest(actual, norm):
                raise _ProviderUploadError("Chunk SHA-256 mismatch", status=HTTPStatus.UNPROCESSABLE_ENTITY)
        dest = self._chunk_path(upload_id, chunk_index)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(f".tmp.{threading.get_ident()}")
        with self._lock:
            self._check_disk_headroom(len(data))
            try:
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, dest)
            finally:
                tmp.unlink(missing_ok=True)
        return {
            "upload_id": upload_id,
            "chunk_index": chunk_index,
            "bytes_written": len(data),
            "chunk_sha256": f"sha256:{actual}",
        }

    def read_chunk_path(self, upload_id: str, chunk_index: int) -> Path:
        path = self._chunk_path(upload_id, chunk_index)
        if not path.is_file():
            raise _ProviderUploadError("Uploaded chunk not found", status=HTTPStatus.NOT_FOUND)
        return path

    @staticmethod
    def _peer_ssl_context(url: str) -> ssl.SSLContext:
        ca_file = os.environ.get("VPSAGG_PROVIDER_CA_FILE", "").strip() or None
        if is_reverse_relay_endpoint(url, os.environ.get("VPSAGG_REVERSE_RELAY_ORIGIN", "").strip()):
            ca_file = None
        context = ssl.create_default_context(cafile=ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        return context

    def _fetch_peer_chunk(self, url: str, token: str, dest: Path) -> None:
        parsed = urlparse(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise _ProviderUploadError("Invalid peer chunk URL")
        if parsed.scheme == "http" and not _is_loopback_bind(parsed.hostname):
            raise _ProviderUploadError("Peer chunk sync requires HTTPS outside loopback", status=HTTPStatus.FORBIDDEN)
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/octet-stream",
            },
        )
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        handlers = [urllib.request.ProxyHandler({}), NoRedirect()]
        if parsed.scheme == "https":
            handlers.append(urllib.request.HTTPSHandler(context=self._peer_ssl_context(url)))
        opener = urllib.request.build_opener(*handlers)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(f".peer.{threading.get_ident()}")
        try:
            with opener.open(req, timeout=45) as resp, open(tmp, "wb") as out:
                while True:
                    block = resp.read(256 * 1024)
                    if not block:
                        break
                    out.write(block)
            os.replace(tmp, dest)
        except urllib.error.HTTPError as exc:
            status_code = HTTPStatus.CONFLICT if exc.code == 404 else HTTPStatus.BAD_GATEWAY
            raise _ProviderUploadError(
                f"Peer chunk fetch failed with HTTP {exc.code}",
                status=status_code,
            ) from None
        except OSError as exc:
            raise _ProviderUploadError(
                f"Peer chunk fetch network error: {exc}",
                status=HTTPStatus.BAD_GATEWAY,
            ) from None
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def assemble(
        self,
        upload_id: str,
        *,
        content_hash: str,
        file_name: str,
        size_bytes: int,
        chunk_size: int,
        total_chunks: int,
        chunk_sources: dict,
    ) -> dict:
        norm_hash = normalize_hash(content_hash)
        if not _SHA256_HASH_RE.fullmatch(norm_hash):
            raise _ProviderUploadError("Invalid content_hash", status=HTTPStatus.UNPROCESSABLE_ENTITY)
        if size_bytes <= 0 or total_chunks <= 0 or chunk_size <= 0:
            raise _ProviderUploadError("Invalid assemble geometry", status=HTTPStatus.UNPROCESSABLE_ENTITY)
        self._check_disk_headroom(size_bytes * 2)

        sdir = self._session_dir(upload_id)
        chunks_dir = sdir / "chunks"
        chunks_dir.mkdir(parents=True, exist_ok=True)

        missing_fetches: list = []
        local_count = 0
        for idx in range(total_chunks):
            cpath = self._chunk_path(upload_id, idx)
            if cpath.is_file():
                local_count += 1
                continue
            src = chunk_sources.get(str(idx))
            if not isinstance(src, dict) or not src.get("url") or not src.get("token"):
                raise _ProviderUploadError(
                    f"Missing chunk {idx} locally and no peer source provided",
                    status=HTTPStatus.CONFLICT,
                )
            missing_fetches.append((idx, str(src["url"]), str(src["token"]), cpath))

        if missing_fetches:
            workers = min(4, len(missing_fetches))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(self._fetch_peer_chunk, url, tok, cpath)
                    for _, url, tok, cpath in missing_fetches
                ]
                for fut in futures:
                    fut.result()

        self.replicas_root.mkdir(parents=True, exist_ok=True)
        assembled_fd, assembled_name = tempfile.mkstemp(prefix=".assembling-", dir=self.replicas_root)
        assembled_tmp = Path(assembled_name)
        digest = hashlib.sha256()
        cat_chunk_size = catalog_chunk_size(size_bytes)
        collect_cat_chunks = (
            max(1, (size_bytes + cat_chunk_size - 1) // cat_chunk_size) <= MAX_CATALOG_CHUNKS
        )
        cat_chunk_hashes: list[str] = []
        cat_chunk_digest = hashlib.sha256()
        cat_chunk_bytes = 0
        written_total = 0
        try:
            with os.fdopen(assembled_fd, "wb") as out:
                for idx in range(total_chunks):
                    cpath = self._chunk_path(upload_id, idx)
                    if not cpath.is_file():
                        raise _ProviderUploadError(f"Missing chunk {idx} during assembly", status=HTTPStatus.CONFLICT)
                    with open(cpath, "rb") as src_fh:
                        while True:
                            block = src_fh.read(1024 * 1024)
                            if not block:
                                break
                            digest.update(block)
                            out.write(block)
                            written_total += len(block)
                            if collect_cat_chunks:
                                view = memoryview(block)
                                pos = 0
                                while pos < len(view):
                                    take = min(len(view) - pos, cat_chunk_size - cat_chunk_bytes)
                                    cat_chunk_digest.update(view[pos : pos + take])
                                    cat_chunk_bytes += take
                                    pos += take
                                    if cat_chunk_bytes == cat_chunk_size:
                                        cat_chunk_hashes.append(cat_chunk_digest.hexdigest())
                                        cat_chunk_digest = hashlib.sha256()
                                        cat_chunk_bytes = 0
            if collect_cat_chunks and cat_chunk_bytes > 0:
                cat_chunk_hashes.append(cat_chunk_digest.hexdigest())
            if written_total != size_bytes:
                raise _ProviderUploadError(
                    f"Assembled size mismatch: expected {size_bytes}, got {written_total}",
                    status=HTTPStatus.UNPROCESSABLE_ENTITY,
                )
            actual_hash = f"sha256:{digest.hexdigest()}"
            if actual_hash != norm_hash:
                raise _ProviderUploadError(
                    f"Assembled SHA-256 mismatch: expected {norm_hash}, got {actual_hash}",
                    status=HTTPStatus.UNPROCESSABLE_ENTITY,
                )

            replica_dest = self.replicas_root / norm_hash.replace(":", "_")
            os.replace(assembled_tmp, replica_dest)
            try:
                os.chmod(replica_dest, 0o600)
            except OSError:
                pass
            record = self.replica_catalog.register_replica(
                replica_dest,
                content_hash=norm_hash,
                file_name=file_name,
                precomputed_chunk_size=cat_chunk_size,
                precomputed_chunk_hashes=tuple(cat_chunk_hashes) if collect_cat_chunks else (),
                expected_size=size_bytes,
            )
            with self.catalog._lock:
                self.catalog.records.setdefault(norm_hash, record)
        finally:
            try:
                assembled_tmp.unlink()
            except OSError:
                pass

        return {
            "status": "assembled",
            "upload_id": upload_id,
            "content_hash": norm_hash,
            "size_bytes": size_bytes,
            "chunk_size": record.chunk_size,
            "chunk_hashes": list(record.chunk_hashes or ()),
            "chunks_local": local_count,
            "chunks_fetched": len(missing_fetches),
        }

    def cleanup_session(self, upload_id: str) -> bool:
        sdir = self._session_dir(upload_id)
        if not sdir.exists():
            return False
        shutil.rmtree(sdir, ignore_errors=True)
        return True

    def cleanup_replica(self, content_hash: str) -> bool:
        with self._lock:
            removed = self.replica_catalog.remove_replica(content_hash)
            if removed and self.replica_catalog is not self.catalog:
                norm = normalize_hash(content_hash)
                current = self.catalog.records.get(norm)
                if current and current.path.parent == self.replicas_root:
                    self.catalog.records.pop(norm, None)
            return removed


def build_handler(
    catalog: FileCatalog,
    token: Optional[str] = None,
    *,
    node_id: Optional[str] = None,
    node_token: Optional[str] = None,
    expected_self_peer_id: Optional[str] = None,
    localapi_client: Optional[TailscaleLocalAPIClient] = None,
    allow_unauthenticated: bool = False,
    transport_mode: str = TRANSPORT_MODE_OVERLAY,
    require_localapi_identity: bool = True,
    health_instance: Optional[str] = None,
):
    transport_mode = _validated_transport_mode(transport_mode)
    if not isinstance(require_localapi_identity, bool):
        raise ValueError("require_localapi_identity must be a boolean")
    if bool(node_id) != bool(node_token):
        raise ValueError("node_id and node_token must be configured together")
    if not require_localapi_identity:
        if transport_mode != TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
            raise ValueError(
                "require_localapi_identity=False is supported only by token_tls_gateway"
            )
        if not node_id or not node_token or token or allow_unauthenticated:
            raise ValueError(
                "token_tls_gateway requires dynamic Provider authentication"
            )
        if expected_self_peer_id is not None or localapi_client is not None:
            raise ValueError(
                "direct_https token_tls_gateway must not configure Headscale LocalAPI identity"
            )
        canonical_self_peer_id = None
        overlay_client = None
    elif transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY and (
        not node_id
        or not node_token
        or token
        or allow_unauthenticated
        or localapi_client is None
    ):
        raise ValueError(
            "token_tls_gateway requires dynamic Provider authentication and an explicit LocalAPI client"
        )
    elif node_token:
        canonical_self_peer_id = _canonical_peer_id(expected_self_peer_id)
        if canonical_self_peer_id is None:
            raise ValueError(
                "expected_self_peer_id is required for dynamic Provider tokens "
                "and must be a canonical Headscale peer ID"
            )
        overlay_client = localapi_client or TailscaleLocalAPIClient()
        # ``build_handler`` is also used directly by embedders, so it performs
        # the tailscaled/Self half of startup validation itself. ``serve`` adds
        # the listener-address read-back before opening a TCP socket.
        _verified_local_status(overlay_client, canonical_self_peer_id)
    else:
        if expected_self_peer_id is not None:
            raise ValueError("expected_self_peer_id requires dynamic Provider authentication")
        canonical_self_peer_id = None
        overlay_client = None

    upload_manager = _ProviderUploadManager(catalog)

    class ProviderHandler(BaseHTTPRequestHandler):
        server_version = "VPSAggProvider/0.1"
        protocol_version = "HTTP/1.1"
        _requests_served = 0

        def handle_one_request(self) -> None:
            self._requests_served += 1
            super().handle_one_request()
            if self._requests_served >= MAX_KEEPALIVE_REQUESTS:
                self.close_connection = True

        def end_headers(self) -> None:
            if (
                self._requests_served >= MAX_KEEPALIVE_REQUESTS
                and not self.close_connection
            ):
                self.send_header("Connection", "close")
            super().end_headers()

        def _reject_request_body(self) -> bool:
            # GET and HEAD carry no body. An unread body would be parsed as
            # the next request on a persistent connection, so refuse it.
            if self.headers.get("Transfer-Encoding") is None and self.headers.get(
                "Content-Length", "0"
            ).strip() in {"", "0"}:
                return False
            self.send_error(HTTPStatus.BAD_REQUEST, "Request body is not allowed")
            return True

        def do_GET(self) -> None:
            if self._reject_request_body():
                return
            parsed = urlparse(self.path)
            if parsed.path == "/agent/health":
                result = {"status": "ok", "upload_capable": upload_manager.available()}
                if node_id and transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY and not require_localapi_identity:
                    result["node_id"] = node_id
                    if health_instance:
                        result["instance"] = health_instance
                self._send_json(result)
                return
            if parsed.path == "/agent/manifest":
                if not self._is_metadata_authorized():
                    self.send_error(HTTPStatus.UNAUTHORIZED, "Manifest authorization required")
                    return
                self._send_json(catalog.manifests())
                return
            chunk_match = _UPLOAD_CHUNK_PATH_RE.fullmatch(parsed.path)
            if chunk_match:
                upload_id, idx_raw = chunk_match.group(1), chunk_match.group(2)
                if not self._verify_upload_bearer(op="chunk_get", upload_id=upload_id):
                    self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid upload peer read token")
                    return
                try:
                    cpath = upload_manager.read_chunk_path(upload_id, int(idx_raw))
                    csize = cpath.stat().st_size
                except _ProviderUploadError as exc:
                    self.send_error(exc.status, str(exc))
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(csize))
                self.end_headers()
                with open(cpath, "rb") as fh:
                    while True:
                        block = fh.read(64 * 1024)
                        if not block:
                            break
                        self.wfile.write(block)
                return
            if not parsed.path.startswith("/agent/files/"):
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            content_hash = normalize_hash(parsed.path.removeprefix("/agent/files/"))
            authorized, token_expires_at, token_claims = self._authorization_context(content_hash)
            if not authorized:
                self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid transfer token")
                return
            if not self._is_transport_authorized(token_claims):
                self.send_error(HTTPStatus.FORBIDDEN, "Transfer transport is not authorized")
                return

            record = catalog.get(content_hash)
            if not record:
                self.send_error(HTTPStatus.NOT_FOUND, "Content hash not found")
                return
            try:
                handle = _open_record(record)
            except OSError:
                self.send_error(HTTPStatus.CONFLICT, "Catalog entry changed; refresh required")
                return

            try:
                start, end, partial = parse_range(self.headers.get("Range"), record.size_bytes)
            except ValueError as exc:
                handle.close()
                body = str(exc).encode("utf-8")
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{record.size_bytes}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                return

            if not self._is_range_authorized(
                token_claims,
                start=start,
                end=end,
                partial=partial,
                size_bytes=record.size_bytes,
            ):
                handle.close()
                self.send_error(HTTPStatus.FORBIDDEN, "Transfer byte range is not authorized")
                return

            content_length = 0 if record.size_bytes == 0 else end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", record.mime_type)
            self.send_header("Content-Length", str(content_length))
            self.send_header("Content-Disposition", _content_disposition(record.file_name))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("ETag", f'"{record.content_hash}"')
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{record.size_bytes}")
            self.end_headers()
            if record.size_bytes == 0:
                handle.close()
                return
            with handle:
                handle.seek(start)
                remaining = content_length
                while remaining > 0:
                    # Dynamic capabilities are checked throughout a long
                    # response, not only before headers are sent.  Closing the
                    # stream at expiry makes the consumer reject the short
                    # body and renew/reauthorize instead of carrying a revoked
                    # identity's transfer indefinitely.
                    if token_expires_at is not None and int(time.time()) >= token_expires_at:
                        self.close_connection = True
                        return
                    chunk = handle.read(min(64 * 1024, remaining))
                    if not chunk:
                        # A short body must end the connection; otherwise the
                        # consumer would wait for bytes that never arrive.
                        self.close_connection = True
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def do_HEAD(self) -> None:
            if self._reject_request_body():
                return
            parsed = urlparse(self.path)
            if not parsed.path.startswith("/agent/files/"):
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            content_hash = normalize_hash(parsed.path.removeprefix("/agent/files/"))
            authorized, _token_expires_at, token_claims = self._authorization_context(content_hash)
            if not authorized:
                self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid transfer token")
                return
            if not self._is_transport_authorized(token_claims):
                self.send_error(HTTPStatus.FORBIDDEN, "Transfer transport is not authorized")
                return
            record = catalog.get(content_hash)
            if not record:
                self.send_error(HTTPStatus.NOT_FOUND, "Content hash not found")
                return
            try:
                handle = _open_record(record)
            except OSError:
                self.send_error(HTTPStatus.CONFLICT, "Catalog entry changed; refresh required")
                return
            handle.close()
            try:
                start, end, partial = parse_range(self.headers.get("Range"), record.size_bytes)
            except ValueError:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{record.size_bytes}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not self._is_range_authorized(
                token_claims,
                start=start,
                end=end,
                partial=partial,
                size_bytes=record.size_bytes,
            ):
                self.send_error(HTTPStatus.FORBIDDEN, "Transfer byte range is not authorized")
                return
            content_length = 0 if record.size_bytes == 0 else end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", record.mime_type)
            self.send_header("Content-Length", str(content_length))
            self.send_header("ETag", f'"{record.content_hash}"')
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{record.size_bytes}")
            self.end_headers()

        def _authorization_context(
            self,
            content_hash: str,
        ) -> tuple[bool, Optional[int], Optional[dict[str, object]]]:
            if not token and not node_token:
                return allow_unauthenticated, None, None
            authorization = self.headers.get("Authorization", "")
            scheme, separator, supplied = authorization.partition(" ")
            if not separator or scheme.lower() != "bearer" or not supplied or supplied != supplied.strip():
                return False, None, None
            if token and hmac.compare_digest(supplied, token):
                return True, None, None
            if not node_id or not node_token:
                return False, None, None
            plan_id = self.headers.get("X-VPSAgg-Plan-ID")
            consumer_id = self.headers.get("X-VPSAgg-Consumer-ID")
            if not self._valid_scope_header(plan_id) or not self._valid_scope_header(consumer_id):
                return False, None, None
            try:
                claims = verify_transfer_token(
                    supplied,
                    node_token,
                    provider_id=node_id,
                    consumer_id=consumer_id,
                    content_hash=content_hash,
                    plan_id=plan_id,
                )
            except (TransferTokenError, TypeError, ValueError) as exc:
                self.log_error(
                    "transfer authorization rejected (%s)",
                    _transfer_token_rejection_code(exc),
                )
                return False, None, None
            return True, int(claims["exp"]), claims

        def _is_transport_authorized(self, claims: Optional[dict[str, object]]) -> bool:
            server_address = getattr(self.server, "server_address", None)
            listener = server_address[0] if isinstance(server_address, tuple) and server_address else None
            listener_address = _literal_ip(listener)

            # Static tokens and unauthenticated mode exist only for an isolated
            # loopback lab. They never turn a remote cleartext listener into a
            # trusted Overlay endpoint.
            if claims is None:
                return bool(listener_address and listener_address.is_loopback)

            client_address = getattr(self, "client_address", None)
            source = client_address[0] if isinstance(client_address, tuple) and client_address else None
            source_address = _literal_ip(source)
            if listener_address is None or source_address is None:
                return False

            overlay_provider = claims.get("overlay_provider")
            if transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
                # This listener is the cleartext final hop of an explicitly
                # configured end-to-end TLS gateway. Both the listener and
                # its reverse proxy must remain on loopback. Never trust
                # X-Forwarded-For or another proxy header as a replacement for
                # the socket-level loopback boundary.
                if not (listener_address.is_loopback and source_address.is_loopback):
                    return False
                if not require_localapi_identity:
                    if overlay_provider != "direct_https" or not node_id:
                        return False
                    provider_peer_id = claims.get("provider_peer_id")
                    consumer_peer_id = claims.get("consumer_peer_id")
                    consumer_id_claim = claims.get("consumer_id")
                    return bool(
                        isinstance(provider_peer_id, str)
                        and isinstance(consumer_peer_id, str)
                        and isinstance(consumer_id_claim, str)
                        and hmac.compare_digest(provider_peer_id, node_id)
                        and hmac.compare_digest(consumer_peer_id, consumer_id_claim)
                    )
                if overlay_client is None or canonical_self_peer_id is None:
                    return False
                if overlay_provider == "headscale":
                    provider_peer_id = _canonical_peer_id(claims.get("provider_peer_id"))
                    consumer_peer_id = _canonical_peer_id(claims.get("consumer_peer_id"))
                    if (
                        provider_peer_id is None
                        or consumer_peer_id is None
                        or not hmac.compare_digest(provider_peer_id, canonical_self_peer_id)
                    ):
                        return False
                elif overlay_provider == "direct_https" and node_id:
                    provider_peer_id = claims.get("provider_peer_id")
                    consumer_peer_id = claims.get("consumer_peer_id")
                    consumer_id_claim = claims.get("consumer_id")
                    if not (
                        isinstance(provider_peer_id, str)
                        and isinstance(consumer_peer_id, str)
                        and isinstance(consumer_id_claim, str)
                        and hmac.compare_digest(provider_peer_id, node_id)
                        and hmac.compare_digest(consumer_peer_id, consumer_id_claim)
                    ):
                        return False
                else:
                    return False
                try:
                    _verified_local_status(overlay_client, canonical_self_peer_id)
                except Exception:
                    return False
                return True

            if overlay_client is None or canonical_self_peer_id is None:
                return False

            provider_peer_id = _canonical_peer_id(claims.get("provider_peer_id"))
            consumer_peer_id = _canonical_peer_id(claims.get("consumer_peer_id"))
            if (
                overlay_provider != "headscale"
                or provider_peer_id is None
                or consumer_peer_id is None
                or not hmac.compare_digest(provider_peer_id, canonical_self_peer_id)
            ):
                return False

            try:
                # Re-read tailscaled on every HEAD and GET. A stopped daemon,
                # revoked local identity, changed bind, or changed peer mapping
                # therefore fails before the export path is even looked up.
                status = _verified_local_status(overlay_client, canonical_self_peer_id)
                if not _status_owns_listener(status, str(listener_address)):
                    return False
                identity = overlay_client.whois(
                    str(source_address),
                    expected_peer_id=consumer_peer_id,
                )
            except Exception:
                # LocalAPI errors are intentionally collapsed to one response:
                # never reflect socket paths, peer details, or auth material.
                return False

            observed_peer_id = _canonical_peer_id(getattr(identity, "peer_id", None))
            observed_address = _literal_ip(getattr(identity, "address", None))
            return bool(
                observed_peer_id is not None
                and hmac.compare_digest(observed_peer_id, consumer_peer_id)
                and observed_address == source_address
            )

        def _is_authorized(self, content_hash: str) -> bool:
            authorized, _expires_at, _claims = self._authorization_context(content_hash)
            return authorized

        @staticmethod
        def _is_range_authorized(
            claims: Optional[dict[str, object]],
            *,
            start: int,
            end: int,
            partial: bool,
            size_bytes: int,
        ) -> bool:
            """Apply a control-plane byte grant to the actual HTTP response."""
            if not claims or "range_start" not in claims:
                # Static local-development tokens have no dynamic claims. Every
                # dynamic token is rejected by verify_transfer_token unless it
                # carries an explicit control-plane byte grant.
                return True
            range_start = claims.get("range_start")
            range_length = claims.get("range_length")
            if not isinstance(range_start, int) or not isinstance(range_length, int):
                return False
            if size_bytes == 0:
                return not partial and range_start == 0 and range_length == 0
            if range_length <= 0:
                return False
            requested_start = start if partial else 0
            requested_end = end if partial else size_bytes - 1
            return (
                requested_start >= range_start
                and requested_end + 1 <= range_start + range_length
            )

        def _is_metadata_authorized(self) -> bool:
            if allow_unauthenticated and not token and not node_token:
                return True
            authorization = self.headers.get("Authorization", "")
            scheme, separator, supplied = authorization.partition(" ")
            if not separator or scheme.lower() != "bearer" or not supplied:
                return False
            # Dynamic transfer tokens are content-scoped and cannot authorize a
            # catalog listing. A node token is accepted only for this explicit
            # management endpoint; production must protect the HTTP hop.
            return bool(
                (token and hmac.compare_digest(supplied, token))
                or (node_token and hmac.compare_digest(supplied, node_token))
            )

        @staticmethod
        def _valid_scope_header(value: Optional[str]) -> bool:
            return bool(
                value
                and len(value) <= 64
                and value == value.strip()
                and all(ord(character) >= 0x20 and ord(character) != 0x7F for character in value)
            )

        def log_message(self, fmt: str, *args) -> None:
            if os.environ.get("VPSAGG_AGENT_QUIET") == "1":
                return
            super().log_message(fmt, *args)

        def _verify_upload_bearer(
            self,
            *,
            op: str,
            upload_id: Optional[str] = None,
            content_hash: Optional[str] = None,
        ) -> Optional[dict]:
            if allow_unauthenticated and not token and not node_token:
                return {"op": op}
            authorization = self.headers.get("Authorization", "")
            scheme, separator, supplied = authorization.partition(" ")
            if not separator or scheme.lower() != "bearer" or not supplied or supplied != supplied.strip():
                return None
            if not node_id or not node_token:
                return None
            try:
                return verify_upload_token(
                    supplied,
                    node_token,
                    provider_id=node_id,
                    op=op,
                    upload_id=upload_id,
                    content_hash=content_hash,
                )
            except (TransferTokenError, ValueError, TypeError):
                return None

        def _read_exact_body(self, max_bytes: int) -> Optional[bytes]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.strip().isdigit():
                self.send_error(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
                return None
            length = int(raw_len.strip())
            if length < 0 or length > max_bytes:
                self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Payload exceeds limit")
                return None
            remaining = length
            bufs: list[bytes] = []
            while remaining > 0:
                piece = self.rfile.read(min(256 * 1024, remaining))
                if not piece:
                    self.close_connection = True
                    self.send_error(HTTPStatus.BAD_REQUEST, "Incomplete request body")
                    return None
                bufs.append(piece)
                remaining -= len(piece)
            return b"".join(bufs)

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            chunk_match = _UPLOAD_CHUNK_PATH_RE.fullmatch(parsed.path)
            if not chunk_match:
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            upload_id, idx_raw = chunk_match.group(1), chunk_match.group(2)
            grant = self._verify_upload_bearer(op="chunk_put", upload_id=upload_id)
            if not grant:
                self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid upload token")
                return
            chunk_index = int(idx_raw)
            expected_size = None
            if "size_bytes" in grant:
                size_bytes = grant["size_bytes"]
                chunk_size = grant.get("chunk_size", 0)
                lane_count = grant.get("lane_count", 0)
                if not (
                    0 < chunk_size <= _MAX_UPLOAD_CHUNK_BYTES and 0 < lane_count <= 8
                    and chunk_index % lane_count == grant.get("lane_index")
                    and chunk_index * chunk_size < size_bytes
                ):
                    self.send_error(HTTPStatus.FORBIDDEN, "Chunk is outside the upload grant")
                    return
                expected_size = min(chunk_size, size_bytes - chunk_index * chunk_size)
            body = self._read_exact_body(expected_size or _MAX_UPLOAD_CHUNK_BYTES)
            if body is None:
                return
            if expected_size is not None and len(body) != expected_size:
                self.send_error(HTTPStatus.UNPROCESSABLE_ENTITY, "Chunk length does not match the upload grant")
                return
            try:
                upload_manager.reap_expired()
                res = upload_manager.write_chunk(
                    upload_id,
                    chunk_index,
                    body,
                    expected_sha256=self.headers.get("X-Chunk-SHA256"),
                )
            except _ProviderUploadError as exc:
                self.send_error(exc.status, str(exc))
                return
            self._send_json(res)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            assemble_match = _UPLOAD_ASSEMBLE_PATH_RE.fullmatch(parsed.path)
            if not assemble_match:
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            upload_id = assemble_match.group(1)
            body = self._read_exact_body(4 * MIB)
            if body is None:
                return
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self.send_error(HTTPStatus.BAD_REQUEST, "Invalid JSON payload")
                return
            content_hash = str(payload.get("content_hash") or "")
            if not self._verify_upload_bearer(op="assemble", upload_id=upload_id, content_hash=content_hash):
                self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid assemble token")
                return
            try:
                res = upload_manager.assemble(
                    upload_id,
                    content_hash=content_hash,
                    file_name=str(payload.get("file_name") or "upload.bin"),
                    size_bytes=int(payload.get("size_bytes") or 0),
                    chunk_size=int(payload.get("chunk_size") or 0),
                    total_chunks=int(payload.get("total_chunks") or 0),
                    chunk_sources=payload.get("chunk_sources") or {},
                )
            except _ProviderUploadError as exc:
                self.send_error(exc.status, str(exc))
                return
            except Exception as exc:
                self.send_error(HTTPStatus.BAD_GATEWAY, f"Peer assemble failed: {exc}")
                return
            self._send_json(res)

        def do_DELETE(self) -> None:
            if self._reject_request_body():
                return
            parsed = urlparse(self.path)
            session_match = _UPLOAD_SESSION_PATH_RE.fullmatch(parsed.path)
            if session_match:
                upload_id = session_match.group(1)
                if not self._verify_upload_bearer(op="cleanup", upload_id=upload_id):
                    self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid cleanup token")
                    return
                removed = upload_manager.cleanup_session(upload_id)
                self._send_json({"ok": True, "removed": removed})
                return
            replica_match = _UPLOAD_REPLICA_PATH_RE.fullmatch(parsed.path)
            if replica_match:
                content_hash = normalize_hash(replica_match.group(1))
                if not self._verify_upload_bearer(op="cleanup", content_hash=content_hash):
                    self.send_error(HTTPStatus.UNAUTHORIZED, "Invalid cleanup token")
                    return
                removed = upload_manager.cleanup_replica(content_hash)
                self._send_json({"ok": True, "removed": removed})
                return
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

        def _send_json(self, payload) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ProviderHandler


def serve(
    root: Path,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    token: Optional[str] = None,
    *,
    node_id: Optional[str] = None,
    node_token: Optional[str] = None,
    expected_self_peer_id: Optional[str] = None,
    localapi_client: Optional[TailscaleLocalAPIClient] = None,
    allow_unauthenticated: bool = False,
    transport_mode: str = TRANSPORT_MODE_OVERLAY,
    require_localapi_identity: bool = True,
    socket_timeout_seconds: float = DEFAULT_SOCKET_TIMEOUT_SECONDS,
    max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
    publication_root: Optional[Path] = None,
    health_instance: Optional[str] = None,
) -> BoundedThreadingHTTPServer:
    # Validate resource limits and the transport boundary before LocalAPI or
    # filesystem work so bad production configuration cannot partially
    # initialize the Provider.
    transport_mode = _validated_transport_mode(transport_mode)
    if not isinstance(require_localapi_identity, bool):
        raise ValueError("require_localapi_identity must be a boolean")
    socket_timeout_seconds = _validated_socket_timeout(socket_timeout_seconds)
    max_concurrent_requests = _validated_max_concurrent_requests(
        max_concurrent_requests
    )
    if not is_safe_provider_bind_host(host):
        raise ValueError(
            "cleartext provider listeners must bind to loopback or a literal Overlay IP"
        )
    if bool(node_id) != bool(node_token):
        raise ValueError("node_id and node_token must be configured together")
    if (token or allow_unauthenticated) and not _is_loopback_bind(host):
        raise ValueError("static or unauthenticated Provider mode requires a loopback listener")
    if not require_localapi_identity and transport_mode != TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
        raise ValueError(
            "require_localapi_identity=False is supported only by token_tls_gateway"
        )
    if transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
        if not _is_loopback_bind(host):
            raise ValueError("token_tls_gateway requires an explicit loopback listener")
        if not node_id or not node_token or token or allow_unauthenticated:
            raise ValueError(
                "token_tls_gateway requires dynamic Provider authentication"
            )
        if require_localapi_identity:
            if localapi_client is None:
                raise ValueError(
                    "token_tls_gateway requires an explicit managed LocalAPI client"
                )
        elif expected_self_peer_id is not None or localapi_client is not None:
            raise ValueError(
                "direct_https token_tls_gateway must not configure Headscale LocalAPI identity"
            )

    overlay_client = localapi_client
    if node_token and require_localapi_identity:
        canonical_self_peer_id = _canonical_peer_id(expected_self_peer_id)
        if canonical_self_peer_id is None:
            raise ValueError(
                "expected_self_peer_id is required for dynamic Provider tokens "
                "and must be a canonical Headscale peer ID"
            )
        overlay_client = overlay_client or TailscaleLocalAPIClient()
        startup_status = _verified_local_status(overlay_client, canonical_self_peer_id)
        if (
            transport_mode == TRANSPORT_MODE_OVERLAY
            and not _status_owns_listener(startup_status, host)
        ):
            raise ValueError("Provider listener is not owned by the configured tailscaled identity")
    elif not node_token and expected_self_peer_id is not None:
        raise ValueError("expected_self_peer_id requires dynamic Provider authentication")

    catalog = FileCatalog(root) if publication_root is None else PublicationCatalog(root, publication_root)
    catalog.refresh()
    server = BoundedThreadingHTTPServer(
        (host, port),
        build_handler(
            catalog,
            token=token,
            node_id=node_id,
            node_token=node_token,
            expected_self_peer_id=expected_self_peer_id,
            localapi_client=overlay_client,
            allow_unauthenticated=allow_unauthenticated,
            transport_mode=transport_mode,
            require_localapi_identity=require_localapi_identity,
            health_instance=health_instance,
        ),
        socket_timeout_seconds=socket_timeout_seconds,
        max_concurrent_requests=max_concurrent_requests,
    )
    # The supervisor refreshes this catalog before publishing inventory.  The
    # request handler closes over the same object, so newly added and removed
    # files become visible without restarting the listener.
    server.vpsagg_catalog = catalog  # type: ignore[attr-defined]
    return server


def _is_loopback_bind(host: str) -> bool:
    if host.rstrip(".").lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a minimal VPSAggregation provider file server")
    parser.add_argument("--root", default=os.environ.get("VPSAGG_FILE_ROOT", "./shared"), help="Directory to serve")
    parser.add_argument("--host", default=os.environ.get("VPSAGG_AGENT_HOST", DEFAULT_HOST), help="Listen host")
    parser.add_argument("--port", type=int, default=int(os.environ.get("VPSAGG_AGENT_PORT", DEFAULT_PORT)), help="Listen port")
    parser.add_argument("--token", default=os.environ.get("VPSAGG_TRANSFER_TOKEN"), help="Optional static bearer token for local testing")
    parser.add_argument("--node-id", default=os.environ.get("VPSAGG_NODE_ID"), help="Provider node ID for dynamic plan tokens")
    parser.add_argument("--node-token", default=os.environ.get("VPSAGG_NODE_TOKEN"), help="Provider node token used to verify dynamic plan tokens")
    parser.add_argument(
        "--expected-self-peer-id",
        default=os.environ.get("VPSAGG_EXPECTED_SELF_PEER_ID"),
        help="Canonical Headscale peer ID expected from the local tailscaled identity",
    )
    parser.add_argument(
        "--allow-unauthenticated-loopback",
        action="store_true",
        help="Permit an unauthenticated lab server only when bound to loopback",
    )
    parser.add_argument(
        "--transport-mode",
        choices=sorted(TRANSPORT_MODES),
        default=(
            os.environ.get("VPSAGG_PROVIDER_TRANSPORT_MODE")
            or os.environ.get("VPSAGG_TRANSPORT_MODE")
            or TRANSPORT_MODE_OVERLAY
        ),
        help=(
            "Provider transport authorization: overlay, or the explicit "
            "loopback-only token_tls_gateway boundary"
        ),
    )
    parser.add_argument(
        "--no-require-localapi-identity",
        action="store_true",
        default=os.environ.get("VPSAGG_REQUIRE_LOCALAPI_IDENTITY", "true").strip().lower() == "false",
        help="Disable LocalAPI identity checks (only valid for loopback token_tls_gateway)",
    )
    parser.add_argument(
        "--tailscale-socket",
        default=os.environ.get("VPSAGG_TAILSCALE_SOCKET"),
        help="Explicit root-owned managed tailscaled LocalAPI Unix socket",
    )
    parser.add_argument(
        "--socket-timeout-seconds",
        type=float,
        default=DEFAULT_SOCKET_TIMEOUT_SECONDS,
        help="Per-socket read/write timeout (1-60 seconds; default: 10)",
    )
    parser.add_argument(
        "--max-concurrent-requests",
        type=int,
        default=DEFAULT_MAX_CONCURRENT_REQUESTS,
        help="Maximum concurrent Provider handlers (1-256; default: 64)",
    )
    parser.add_argument("--print-manifest", action="store_true", help="Print discovered manifests and exit")
    args = parser.parse_args()
    try:
        _validated_socket_timeout(args.socket_timeout_seconds)
        _validated_max_concurrent_requests(args.max_concurrent_requests)
    except ValueError as exc:
        parser.error(str(exc))
    require_localapi_identity = not bool(args.no_require_localapi_identity)
    if bool(args.node_id) != bool(args.node_token):
        parser.error("--node-id and --node-token must be configured together")
    if args.node_token and require_localapi_identity and _canonical_peer_id(args.expected_self_peer_id) is None:
        parser.error(
            "--expected-self-peer-id is required with --node-token and must be a canonical Headscale peer ID"
        )
    if args.expected_self_peer_id is not None and not args.node_token:
        parser.error("--expected-self-peer-id requires --node-token")
    if not is_safe_provider_bind_host(args.host):
        parser.error(
            "cleartext provider listeners must bind to loopback or a literal Overlay IP; "
            "use a loopback TLS reverse proxy for public service"
        )
    if not args.token and not args.node_token:
        if not args.allow_unauthenticated_loopback:
            parser.error(
                "provider authentication is required; use --allow-unauthenticated-loopback only for an isolated lab"
            )
        if not _is_loopback_bind(args.host):
            parser.error("unauthenticated provider mode requires an explicit loopback host")
    if args.token and not _is_loopback_bind(args.host):
        parser.error("static provider tokens are supported only on an explicit loopback host")
    if not require_localapi_identity and args.transport_mode != TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
        parser.error("--no-require-localapi-identity is supported only by token_tls_gateway")
    if args.transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
        if not _is_loopback_bind(args.host):
            parser.error("token_tls_gateway requires an explicit loopback host")
        if not args.node_token or args.token or args.allow_unauthenticated_loopback:
            parser.error(
                "token_tls_gateway requires dynamic Provider authentication"
            )
        if require_localapi_identity:
            if not args.tailscale_socket:
                parser.error(
                    "token_tls_gateway requires an explicit managed --tailscale-socket"
                )
        elif args.expected_self_peer_id or args.tailscale_socket:
            parser.error(
                "direct_https token_tls_gateway must not configure --expected-self-peer-id or --tailscale-socket"
            )
    if args.tailscale_socket and not args.node_token:
        parser.error("--tailscale-socket requires --node-token")

    root = Path(args.root)
    if args.print_manifest:
        catalog = FileCatalog(root)
        catalog.refresh()
        print(json.dumps(catalog.manifests(), ensure_ascii=False, indent=2))
        return 0

    explicit_localapi = (
        TailscaleLocalAPIClient(args.tailscale_socket)
        if args.tailscale_socket
        else None
    )
    server = serve(
        root,
        host=args.host,
        port=args.port,
        token=args.token,
        node_id=args.node_id,
        node_token=args.node_token,
        expected_self_peer_id=args.expected_self_peer_id,
        allow_unauthenticated=args.allow_unauthenticated_loopback,
        transport_mode=args.transport_mode,
        require_localapi_identity=require_localapi_identity,
        localapi_client=explicit_localapi,
        socket_timeout_seconds=args.socket_timeout_seconds,
        max_concurrent_requests=args.max_concurrent_requests,
    )
    live_catalog = server.vpsagg_catalog  # type: ignore[attr-defined]
    print(f"provider_agent_listening host={args.host} port={args.port} root={root.resolve()} files={len(live_catalog.records)}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
