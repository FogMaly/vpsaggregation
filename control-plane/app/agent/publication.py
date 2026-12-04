"""Publish only complete, hash-verified, explicitly assigned replicas.

The private staging directory is never exported. Downloads and exports remain
separate: checkpoints, partial files and unrelated downloads cannot leak into
the Provider catalog. No server-supplied filesystem path is accepted.
"""

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

MAX_OBJECT_BYTES = 32 * 1024 * 1024
MAX_CACHE_BYTES = 256 * 1024 * 1024


def publish_verified_file(
    download_root: Path, state_root: Path, content_hash: str, size_bytes: int
) -> Path:
    if not isinstance(content_hash, str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", content_hash
    ):
        raise ValueError("invalid publication hash")
    if type(size_bytes) is not int or not 0 < size_bytes <= MAX_OBJECT_BYTES:
        raise ValueError("publication exceeds object limit")
    name = content_hash.replace(":", "_")
    published = state_root / "published"
    staging = state_root / "publication-staging"
    for root in (download_root, state_root):
        if root.is_symlink() or not root.is_dir():
            raise ValueError("publication root is not a managed directory")
    for directory in (published, staging):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("publication cache is not a managed directory")
    destination = published / name
    if destination.exists() or destination.is_symlink():
        _check_file(destination, content_hash, size_bytes)
        return destination
    used = sum(p.lstat().st_size for p in published.iterdir())
    if (
        used + size_bytes > MAX_CACHE_BYTES
        or shutil.disk_usage(state_root).free < size_bytes * 2
    ):
        raise ValueError("publication cache capacity exceeded")
    source_fd = os.open(
        download_root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    )
    temporary = None
    try:
        before = os.fstat(source_fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size != size_bytes:
            raise ValueError("publication source is not a complete regular file")
        descriptor, temporary = tempfile.mkstemp(dir=staging, prefix="publish-")
        digest = hashlib.sha256()
        copied = 0
        with os.fdopen(descriptor, "wb") as target:
            while True:
                block = os.read(source_fd, min(1024 * 1024, size_bytes + 1 - copied))
                if not block:
                    break
                copied += len(block)
                if copied > size_bytes:
                    raise ValueError("publication source changed")
                digest.update(block)
                target.write(block)
            after = os.fstat(source_fd)
            if (
                copied != size_bytes
                or "sha256:" + digest.hexdigest() != content_hash
                or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            ):
                raise ValueError("publication integrity check failed")
            target.flush()
            os.fchmod(target.fileno(), 0o400)
            os.fsync(target.fileno())
        os.replace(temporary, destination)
        directory_fd = os.open(published, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return destination
    finally:
        os.close(source_fd)
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def _check_file(path, content_hash, size_bytes):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != size_bytes:
            raise ValueError("cached publication has invalid size or type")
        digest = hashlib.sha256()
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
        if "sha256:" + digest.hexdigest() != content_hash:
            raise ValueError("cached publication hash mismatch")
