"""Staging store for multi-stream desktop chunked uploads + NAS delivery + auto-cleanup.

Files uploaded from Windows / macOS FogNAS Desktop apps are written in parallel
chunks into an isolated staging directory, SHA-256 verified end-to-end, promoted
into content-addressed relay blobs, and automatically cleaned up once delivered
to the target device (e.g., Synology NAS) or after TTL expiration.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from app.agent.provider_server import catalog_chunk_size, hash_stream_with_chunks
from app.core.config import CONTROL_PLANE_ROOT, settings

_SHA256_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
_UPLOAD_ID_RE = re.compile(r"^upl_[0-9a-f]{20}$")
_O_BINARY = getattr(os, "O_BINARY", 0)
_HASH_READ_BYTES = 1024 * 1024


class DesktopUploadError(ValueError):
    """Domain error for desktop chunked upload validation or state violations."""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def sanitize_upload_filename(raw: str, fallback: str = "upload.bin") -> str:
    """Strip directory traversal and unsafe control characters from an uploaded filename."""
    cleaned = str(raw or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]+", "_", cleaned)
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    if len(cleaned) > 200:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and len(ext) <= 16:
            cleaned = f"{stem[: 200 - len(ext) - 1]}.{ext}"
        else:
            cleaned = cleaned[:200]
    return cleaned


def normalize_content_hash(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if not _SHA256_RE.fullmatch(value):
        raise DesktopUploadError("content_hash must match sha256:<64 hex chars>", status_code=422)
    return value


def _blob_filename(content_hash: str) -> str:
    return normalize_content_hash(content_hash).replace(":", "_")


def _safe_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp-{secrets.token_hex(4)}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


@dataclass
class UploadSessionState:
    upload_id: str
    file_name: str
    size_bytes: int
    content_hash: str
    chunk_size: int
    total_chunks: int
    uploaded_chunks: list[int]
    uploader_node_id: Optional[str]
    target_node_id: Optional[str]
    auto_dispatch: bool
    cleanup_after_delivery: bool
    created_at_unix: float
    expires_at_unix: float
    status: str = "uploading"
    mode: str = "single_relay"
    multi_node_targets: list[dict[str, Any]] = field(default_factory=list)
    target_folder: Optional[str] = None
    manifest_chunk_size: Optional[int] = None
    chunk_hashes: list[str] = field(default_factory=list)


class DesktopUploadStore:
    """Thread-safe filesystem store for desktop upload sessions and relay blobs."""

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self._explicit_root = root_dir
        self._guard = threading.RLock()
        self._session_locks: dict[str, threading.Lock] = {}

    @property
    def root_dir(self) -> Path:
        if self._explicit_root is not None:
            return self._explicit_root
        configured = str(getattr(settings.transfer, "desktop_upload_dir", "") or "").strip()
        if configured:
            return Path(configured)
        return CONTROL_PLANE_ROOT / "data" / "desktop-uploads"

    @property
    def sessions_dir(self) -> Path:
        d = self.root_dir / "sessions"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def blobs_dir(self) -> Path:
        d = self.root_dir / "blobs"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _lock_for(self, upload_id: str) -> threading.Lock:
        with self._guard:
            lock = self._session_locks.get(upload_id)
            if lock is None:
                lock = threading.Lock()
                self._session_locks[upload_id] = lock
            return lock

    def _session_dir(self, upload_id: str) -> Path:
        uid = str(upload_id or "").strip()
        if not _UPLOAD_ID_RE.fullmatch(uid):
            raise DesktopUploadError("Invalid upload_id", status_code=404)
        return self.sessions_dir / uid

    def blob_path(self, content_hash: str) -> Path:
        return self.blobs_dir / _blob_filename(content_hash)

    def blob_meta_path(self, content_hash: str) -> Path:
        return self.blobs_dir / f"{_blob_filename(content_hash)}.json"

    def has_blob(self, content_hash: str, expected_size: Optional[int] = None) -> bool:
        path = self.blob_path(content_hash)
        if not path.is_file():
            return False
        if expected_size is not None:
            try:
                return path.stat().st_size == expected_size
            except OSError:
                return False
        return True

    def get_or_create_relay_token(self) -> str:
        """Return a stable secret token for the internal upload-relay provider node."""
        self.root_dir.mkdir(parents=True, exist_ok=True)
        token_file = self.root_dir / ".relay_token"
        with self._guard:
            if token_file.is_file():
                existing = token_file.read_text(encoding="utf-8").strip()
                if len(existing) >= 32:
                    return existing
            secret_seed = str(getattr(settings.api, "secret_key", "") or "").strip()
            if secret_seed:
                token = hashlib.sha256(f"fognas-desktop-relay:{secret_seed}".encode("utf-8")).hexdigest()
            else:
                token = secrets.token_hex(32)
            token_file.write_text(token, encoding="utf-8")
            try:
                os.chmod(token_file, 0o600)
            except OSError:
                pass
            return token

    def staging_usage_bytes(self) -> int:
        """Compute total bytes currently reserved by active upload sessions and staged blobs."""
        total = 0
        if self.sessions_dir.is_dir():
            for child in self.sessions_dir.iterdir():
                if not child.is_dir():
                    continue
                meta = _read_json(child / "meta.json")
                if meta and meta.get("mode") == "multi_node":
                    continue
                if meta and isinstance(meta.get("size_bytes"), int):
                    total += max(0, int(meta["size_bytes"]))
                else:
                    part = child / "data.part"
                    if part.is_file():
                        try:
                            total += part.stat().st_size
                        except OSError:
                            pass
        if self.blobs_dir.is_dir():
            for item in self.blobs_dir.iterdir():
                if item.is_file() and not item.name.endswith(".json"):
                    try:
                        total += item.stat().st_size
                    except OSError:
                        pass
        return total

    def has_active_blobs(self) -> bool:
        if not self.blobs_dir.is_dir():
            return False
        for item in self.blobs_dir.iterdir():
            if item.is_file() and not item.name.endswith(".json"):
                return True
        return False

    def create_session(
        self,
        *,
        file_name: str,
        size_bytes: int,
        content_hash: str,
        chunk_size: Optional[int] = None,
        uploader_node_id: Optional[str],
        target_node_id: Optional[str],
        auto_dispatch: bool = True,
        cleanup_after_delivery: bool = True,
        skip_storage_reservation: bool = False,
        mode: str = "single_relay",
        multi_node_targets: Optional[list[dict[str, Any]]] = None,
        upload_id: Optional[str] = None,
        target_folder: Optional[str] = None,
    ) -> UploadSessionState:
        norm_hash = normalize_content_hash(content_hash)
        max_bytes = int(getattr(settings.transfer, "desktop_upload_max_bytes", 20 * 1024**3))
        if size_bytes <= 0 or size_bytes > max_bytes:
            raise DesktopUploadError(
                f"size_bytes must be between 1 and {max_bytes}",
                status_code=413 if size_bytes > max_bytes else 422,
            )

        default_chunk = int(getattr(settings.transfer, "desktop_upload_chunk_bytes", 8 * 1024 * 1024))
        effective_chunk = int(chunk_size or default_chunk)
        effective_chunk = max(256 * 1024, min(effective_chunk, 64 * 1024 * 1024))
        total_chunks = max(1, math.ceil(size_bytes / effective_chunk))
        safe_name = sanitize_upload_filename(file_name)
        now = time.time()
        ttl = int(getattr(settings.transfer, "desktop_upload_ttl_seconds", 24 * 3600))

        if upload_id is not None:
            uid = str(upload_id).strip()
            if not _UPLOAD_ID_RE.fullmatch(uid):
                raise DesktopUploadError("Invalid upload_id", status_code=422)
        else:
            uid = f"upl_{secrets.token_hex(10)}"
        meta = {
            "upload_id": uid,
            "file_name": safe_name,
            "size_bytes": int(size_bytes),
            "content_hash": norm_hash,
            "chunk_size": effective_chunk,
            "total_chunks": total_chunks,
            "uploaded_chunks": [],
            "uploader_node_id": uploader_node_id,
            "target_node_id": target_node_id,
            "auto_dispatch": bool(auto_dispatch),
            "cleanup_after_delivery": bool(cleanup_after_delivery),
            "created_at_unix": now,
            "expires_at_unix": now + ttl,
            "status": "uploading",
            "mode": str(mode or "single_relay"),
            "multi_node_targets": list(multi_node_targets or []),
            "target_folder": target_folder,
        }
        reserve = (not skip_storage_reservation) and (meta["mode"] != "multi_node")
        with self._guard:
            self._create_staging_session(meta, reserve_storage=reserve)
        return self._to_state(meta)

    def _create_staging_session(self, meta: dict[str, Any], *, reserve_storage: bool) -> None:
        sdir = self._session_dir(meta["upload_id"])
        size_bytes = meta["size_bytes"]
        if reserve_storage:
            max_total = settings.transfer.desktop_upload_max_total_bytes
            min_free = settings.transfer.desktop_upload_min_free_bytes
            used = self.staging_usage_bytes()
            if used + size_bytes > max_total:
                raise DesktopUploadError(
                    f"Upload staging quota exceeded ({used + size_bytes} > {max_total} bytes); wait for pending NAS deliveries to complete",
                    status_code=507,
                )
            free_bytes = shutil.disk_usage(self.root_dir).free
            if free_bytes - size_bytes < min_free:
                raise DesktopUploadError(
                    f"Insufficient staging disk headroom ({free_bytes} free, need {min_free} reserved)",
                    status_code=507,
                )

        sdir.mkdir(exist_ok=False)
        try:
            if reserve_storage:
                fd = os.open(str(sdir / "data.part"), os.O_RDWR | os.O_CREAT | _O_BINARY, 0o600)
                try:
                    os.ftruncate(fd, size_bytes)
                finally:
                    os.close(fd)
            _safe_write_json(sdir / "meta.json", meta)
        except OSError:
            shutil.rmtree(sdir, ignore_errors=True)
            raise

    def get_session(self, upload_id: str) -> UploadSessionState:
        sdir = self._session_dir(upload_id)
        meta = _read_json(sdir / "meta.json")
        if meta is None:
            raise DesktopUploadError(f"Upload session {upload_id} not found", status_code=404)
        return self._to_state(meta)

    def write_chunk(
        self,
        upload_id: str,
        chunk_index: int,
        data: bytes,
        *,
        expected_chunk_sha256: Optional[str] = None,
    ) -> dict[str, Any]:
        sdir = self._session_dir(upload_id)
        lock = self._lock_for(upload_id)
        with lock:
            meta = _read_json(sdir / "meta.json")
            if meta is None:
                raise DesktopUploadError(f"Upload session {upload_id} not found", status_code=404)
            if meta.get("status") != "uploading":
                raise DesktopUploadError("Upload session is no longer accepting chunks", status_code=409)
            if meta.get("mode") == "multi_node":
                raise DesktopUploadError(
                    "Multi-node upload session chunks must be sent directly to assigned upload targets",
                    status_code=409,
                )
            total_chunks = int(meta["total_chunks"])
            if chunk_index < 0 or chunk_index >= total_chunks:
                raise DesktopUploadError(
                    f"chunk_index {chunk_index} out of range (0..{total_chunks - 1})",
                    status_code=422,
                )
            chunk_size = int(meta["chunk_size"])
            size_bytes = int(meta["size_bytes"])
            offset = chunk_index * chunk_size
            expected_len = min(chunk_size, size_bytes - offset)
            if len(data) != expected_len:
                raise DesktopUploadError(
                    f"Chunk {chunk_index} length mismatch: expected {expected_len}, got {len(data)}",
                    status_code=422,
                )
            actual_digest = hashlib.sha256(data).hexdigest()
            if expected_chunk_sha256:
                norm_expected = expected_chunk_sha256.strip().lower()
                if norm_expected.startswith("sha256:"):
                    norm_expected = norm_expected.split(":", 1)[1]
                if actual_digest != norm_expected:
                    raise DesktopUploadError(
                        f"Chunk {chunk_index} SHA-256 mismatch",
                        status_code=422,
                    )

            part_path = sdir / "data.part"
            fd = os.open(str(part_path), os.O_RDWR | _O_BINARY)
            try:
                os.lseek(fd, offset, os.SEEK_SET)
                view = memoryview(data)
                written = 0
                while written < len(data):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("Short write on upload chunk")
                    written += n
            finally:
                os.close(fd)

            uploaded = set(int(i) for i in meta.get("uploaded_chunks", []))
            uploaded.add(chunk_index)
            meta["uploaded_chunks"] = sorted(uploaded)
            _safe_write_json(sdir / "meta.json", meta)
            return {
                "upload_id": upload_id,
                "chunk_index": chunk_index,
                "bytes_written": len(data),
                "chunk_sha256": f"sha256:{actual_digest}",
                "uploaded_count": len(uploaded),
                "total_chunks": total_chunks,
            }

    def finalize_session(self, upload_id: str) -> tuple[UploadSessionState, Path]:
        sdir = self._session_dir(upload_id)
        lock = self._lock_for(upload_id)
        with lock:
            meta = _read_json(sdir / "meta.json")
            if meta is None:
                raise DesktopUploadError(f"Upload session {upload_id} not found", status_code=404)
            total_chunks = int(meta["total_chunks"])
            uploaded = set(int(i) for i in meta.get("uploaded_chunks", []))
            if len(uploaded) < total_chunks:
                missing = [i for i in range(total_chunks) if i not in uploaded][:10]
                raise DesktopUploadError(
                    f"Upload incomplete: missing {total_chunks - len(uploaded)} chunk(s), e.g. {missing}",
                    status_code=409,
                )
            part_path = sdir / "data.part"
            if not part_path.is_file():
                raise DesktopUploadError("Upload data file missing", status_code=404)

            expected_size = int(meta["size_bytes"])
            actual_size = part_path.stat().st_size
            if actual_size != expected_size:
                raise DesktopUploadError(
                    f"Uploaded file size mismatch: expected {expected_size}, got {actual_size}",
                    status_code=422,
                )

            manifest_chunk_size = catalog_chunk_size(expected_size)
            collect_chunks = expected_size > 8 * 1024 * 1024 or expected_size > manifest_chunk_size
            with open(part_path, "rb") as fh:
                actual_hash, chunk_hash_tuple = hash_stream_with_chunks(
                    fh,
                    chunk_size=manifest_chunk_size,
                    collect_chunks=collect_chunks,
                )
            chunk_hashes = list(chunk_hash_tuple) if collect_chunks else [actual_hash.removeprefix("sha256:")]
            if actual_hash != meta["content_hash"]:
                raise DesktopUploadError(
                    f"Full-file SHA-256 mismatch: expected {meta['content_hash']}, got {actual_hash}",
                    status_code=422,
                )

            blob_dest = self.blob_path(actual_hash)
            blob_dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part_path, blob_dest)

            now = time.time()
            ttl = int(getattr(settings.transfer, "desktop_upload_ttl_seconds", 24 * 3600))
            blob_meta = {
                "content_hash": actual_hash,
                "file_name": meta["file_name"],
                "size_bytes": expected_size,
                "manifest_chunk_size": manifest_chunk_size,
                "chunk_hashes": chunk_hashes,
                "uploader_node_id": meta.get("uploader_node_id"),
                "target_node_id": meta.get("target_node_id"),
                "cleanup_after_delivery": bool(meta.get("cleanup_after_delivery", True)),
                "created_at_unix": now,
                "expires_at_unix": now + ttl,
                "delivered_to": [],
            }
            _safe_write_json(self.blob_meta_path(actual_hash), blob_meta)

            meta["status"] = "completed"
            meta["manifest_chunk_size"] = manifest_chunk_size
            meta["chunk_hashes"] = chunk_hashes
            state = self._to_state(meta)
            shutil.rmtree(sdir, ignore_errors=True)
            with self._guard:
                self._session_locks.pop(upload_id, None)
            return state, blob_dest

    def abort_session(self, upload_id: str) -> bool:
        sdir = self._session_dir(upload_id)
        if not sdir.exists():
            return False
        lock = self._lock_for(upload_id)
        with lock:
            shutil.rmtree(sdir, ignore_errors=True)
        with self._guard:
            self._session_locks.pop(upload_id, None)
        return True

    def record_multi_node_replicas(
        self,
        *,
        content_hash: str,
        file_name: str,
        size_bytes: int,
        uploader_node_id: Optional[str],
        target_node_id: Optional[str],
        cleanup_after_delivery: bool,
        replica_providers: list[dict[str, str]],
    ) -> None:
        """Record overseas multi-node replicas for post-delivery auto-cleanup without writing local blob data."""
        norm_hash = normalize_content_hash(content_hash)
        now = time.time()
        ttl = int(getattr(settings.transfer, "desktop_upload_ttl_seconds", 24 * 3600))
        meta_path = self.blob_meta_path(norm_hash)
        existing = _read_json(meta_path) or {}
        merged_providers: dict[str, dict[str, str]] = {}
        for item in existing.get("replica_providers", []):
            if isinstance(item, dict) and item.get("provider_id") and item.get("base_url"):
                merged_providers[str(item["provider_id"])] = {
                    "provider_id": str(item["provider_id"]),
                    "base_url": str(item["base_url"]),
                }
        for item in replica_providers:
            if item.get("provider_id") and item.get("base_url"):
                merged_providers[str(item["provider_id"])] = {
                    "provider_id": str(item["provider_id"]),
                    "base_url": str(item["base_url"]),
                }
        blob_meta = {
            "content_hash": norm_hash,
            "file_name": file_name,
            "size_bytes": int(size_bytes),
            "uploader_node_id": uploader_node_id,
            "target_node_id": target_node_id,
            "cleanup_after_delivery": bool(cleanup_after_delivery),
            "created_at_unix": now,
            "expires_at_unix": now + ttl,
            "delivered_to": list(existing.get("delivered_to", [])),
            "replica_providers": list(merged_providers.values()),
        }
        _safe_write_json(meta_path, blob_meta)

    def mark_delivered_with_replicas(
        self, content_hash: str, consumer_id: str
    ) -> tuple[bool, list[dict[str, str]]]:
        """Record delivery and return (cleaned, replica_providers_to_cleanup)."""
        try:
            norm_hash = normalize_content_hash(content_hash)
        except DesktopUploadError:
            return False, []
        meta_path = self.blob_meta_path(norm_hash)
        blob_path = self.blob_path(norm_hash)
        meta = _read_json(meta_path)
        if meta is None:
            return False, []
        delivered = set(str(x) for x in meta.get("delivered_to", []))
        delivered.add(consumer_id)
        meta["delivered_to"] = sorted(delivered)
        target_id = str(meta.get("target_node_id") or "")
        replicas = [
            {
                "provider_id": str(item["provider_id"]),
                "base_url": str(item["base_url"]),
            }
            for item in meta.get("replica_providers", [])
            if isinstance(item, dict) and item.get("provider_id") and item.get("base_url")
        ]
        if meta.get("cleanup_after_delivery") and target_id and target_id in delivered:
            try:
                blob_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                return True, replicas
            except OSError:
                return False, []
        _safe_write_json(meta_path, meta)
        return False, []

    def mark_delivered(self, content_hash: str, consumer_id: str) -> bool:
        """Record delivery to a target consumer and clean up temporary relay blob if eligible."""
        cleaned, _ = self.mark_delivered_with_replicas(content_hash, consumer_id)
        return cleaned

    def cleanup_expired(self, *, now_unix: Optional[float] = None) -> dict[str, Any]:
        """Remove expired upload sessions and expired staging blobs."""
        now = float(now_unix if now_unix is not None else time.time())
        cleaned_sessions = 0
        cleaned_blobs: list[str] = []

        if self.sessions_dir.is_dir():
            for child in list(self.sessions_dir.iterdir()):
                if not child.is_dir():
                    continue
                meta = _read_json(child / "meta.json")
                if meta is None:
                    try:
                        expires_at = child.stat().st_mtime + settings.transfer.desktop_upload_ttl_seconds
                    except FileNotFoundError:
                        continue
                else:
                    expires_at = float(meta["expires_at_unix"])
                if expires_at <= now:
                    shutil.rmtree(child, ignore_errors=True)
                    cleaned_sessions += 1

        if self.blobs_dir.is_dir():
            for meta_file in list(self.blobs_dir.glob("*.json")):
                meta = _read_json(meta_file)
                if meta is None:
                    continue
                expires_at = float(meta.get("expires_at_unix", 0))
                if expires_at <= now:
                    ch = str(meta.get("content_hash") or "")
                    if ch:
                        try:
                            self.blob_path(ch).unlink(missing_ok=True)
                            cleaned_blobs.append(ch)
                        except OSError:
                            pass
                    meta_file.unlink(missing_ok=True)

        return {
            "cleaned_sessions": cleaned_sessions,
            "cleaned_blobs": cleaned_blobs,
        }

    @staticmethod
    def _to_state(meta: dict[str, Any]) -> UploadSessionState:
        return UploadSessionState(
            upload_id=str(meta["upload_id"]),
            file_name=str(meta["file_name"]),
            size_bytes=int(meta["size_bytes"]),
            content_hash=str(meta["content_hash"]),
            chunk_size=int(meta["chunk_size"]),
            total_chunks=int(meta["total_chunks"]),
            uploaded_chunks=[int(i) for i in meta.get("uploaded_chunks", [])],
            uploader_node_id=meta.get("uploader_node_id"),
            target_node_id=meta.get("target_node_id"),
            auto_dispatch=bool(meta.get("auto_dispatch", True)),
            cleanup_after_delivery=bool(meta.get("cleanup_after_delivery", True)),
            created_at_unix=float(meta.get("created_at_unix", 0.0)),
            expires_at_unix=float(meta.get("expires_at_unix", 0.0)),
            status=str(meta.get("status", "uploading")),
            mode=str(meta.get("mode", "single_relay")),
            multi_node_targets=list(meta.get("multi_node_targets") or []),
            target_folder=meta.get("target_folder"),
            manifest_chunk_size=(
                int(meta["manifest_chunk_size"])
                if meta.get("manifest_chunk_size") is not None
                else None
            ),
            chunk_hashes=[str(h) for h in (meta.get("chunk_hashes") or [])],
        )


desktop_upload_store = DesktopUploadStore()
