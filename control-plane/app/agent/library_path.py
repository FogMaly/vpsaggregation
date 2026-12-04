"""Human-readable library placement for verified deliveries (shared by control plane and consumer).

Supports two placement modes:
1. Legacy mode (when ``VPSAGG_VOLUME_ROOTS`` is unset): content-addressed files stay
   under ``<output_dir>`` and ``target_folder`` creates a same-volume hard link under
   ``<output_dir>/library/<target_folder>/<file_name>``.
2. Multi-volume account mode (Synology NAS): each volume root (e.g.
   ``/volume3/FogNAS``) keeps private staging under ``<volume_root>/.cas/`` on the
   same filesystem and publishes verified full files into
   ``<volume_root>/<account>/<target_folder>/<file_name>`` with DSM-readable
   permissions/ownership (atomic same-volume move or Btrfs CoW reflink).
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

MAX_TARGET_FOLDER = 255
MAX_FOLDER_DEPTH = 8
MAX_SEGMENT = 64
LIBRARY_DIRNAME = "library"
CAS_DIRNAME = ".cas"
DEFAULT_VOLUME_RESERVE_BYTES = 10 * 1024**3
_FICLONE = 0x40049409

_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"|?*\\]')
_VOLUME_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class TargetFolderError(ValueError):
    pass


@dataclass(frozen=True)
class VolumePlacementTarget:
    volume_name: str
    volume_root: Path
    staging_dir: Path
    account: str
    target_folder: Optional[str]
    placement_mode: str = "move"
    file_mode: Optional[int] = 0o664
    dir_mode: Optional[int] = 0o775
    owner_ids: Optional[tuple[int, int]] = None


def normalize_target_folder(value: Any) -> Optional[str]:
    """Return a safe relative folder like ``影视/2026`` or None for "no folder".

    Rejects (instead of silently rewriting) traversal, absolute paths, hidden
    dot-folders, Synology reserved prefixes (@/#), and control characters.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise TargetFolderError("target_folder must be a string")
    raw = value.strip().replace("\\", "/")
    if not raw or raw == "/":
        return None
    if raw.startswith("/") or raw.startswith("~"):
        raise TargetFolderError("target_folder must be relative")
    segments = []
    for part in raw.split("/"):
        part = part.strip()
        if not part:
            continue
        if part in {".", ".."}:
            raise TargetFolderError("target_folder must not contain . or ..")
        if part.startswith("."):
            raise TargetFolderError("target_folder segment must not start with a dot")
        if _BAD_CHARS.search(part):
            raise TargetFolderError("target_folder contains forbidden characters")
        if part.startswith("@") or part.startswith("#"):
            # Synology reserves @eaDir, #recycle and friends.
            raise TargetFolderError("target_folder segment must not start with @ or #")
        if part.rstrip(" .") != part:
            raise TargetFolderError("target_folder segment must not end with a space or dot")
        if part.split(".", 1)[0].upper() in _RESERVED:
            raise TargetFolderError("target_folder segment is a reserved name")
        if len(part) > MAX_SEGMENT:
            raise TargetFolderError("target_folder segment is too long")
        segments.append(part)
    if not segments:
        return None
    if len(segments) > MAX_FOLDER_DEPTH:
        raise TargetFolderError("target_folder is too deep")
    folder = "/".join(segments)
    if len(folder) > MAX_TARGET_FOLDER:
        raise TargetFolderError("target_folder is too long")
    return folder


def sanitize_library_filename(file_name: Optional[str], fallback: str = "file.bin") -> str:
    """Return a safe single-segment filename guaranteed not to escape destination_dir."""
    raw = str(file_name or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = _BAD_CHARS.sub("_", raw).strip(" .")
    if not cleaned or cleaned in {".", ".."} or cleaned.startswith((".", "@", "#")):
        return fallback
    if cleaned.split(".", 1)[0].upper() in _RESERVED:
        cleaned = f"_{cleaned}"
    if len(cleaned) > 200:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and len(ext) <= 16:
            cleaned = f"{stem[: 200 - len(ext) - 1]}.{ext}"
        else:
            cleaned = cleaned[:200]
    return cleaned


def parse_volume_roots(raw: Optional[str]) -> dict[str, Path]:
    """Parse ``volume3=/volume3/FogNAS,volume2=/volume2/FogNAS`` preserving order."""
    roots: dict[str, Path] = {}
    for entry in str(raw or "").split(","):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        vol, path_str = item.split("=", 1)
        vol = vol.strip()
        path_str = path_str.strip()
        if not vol or not path_str or not _VOLUME_NAME_RE.fullmatch(vol):
            continue
        roots[vol] = Path(path_str)
    return roots


def parse_octal_mode(raw: Optional[str], default: int) -> int:
    text = str(raw or "").strip().lower()
    if not text:
        return default
    if text.startswith("0o"):
        text = text[2:]
    try:
        mode = int(text, 8)
    except ValueError:
        return default
    if 0 <= mode <= 0o777:
        return mode
    return default


def resolve_owner_ids(raw: Optional[str]) -> Optional[tuple[int, int]]:
    """Resolve ``user:group`` or ``uid:gid`` into numeric IDs on POSIX hosts."""
    text = str(raw or "").strip()
    if not text or not hasattr(os, "chown"):
        return None
    user_part, sep, group_part = text.partition(":")
    user_part = user_part.strip()
    group_part = group_part.strip() if sep else ""
    uid = -1
    gid = -1
    if user_part:
        if user_part.isdigit():
            uid = int(user_part)
        else:
            try:
                import pwd

                pw = pwd.getpwnam(user_part)
                uid = pw.pw_uid
                if not group_part:
                    gid = pw.pw_gid
            except (ImportError, KeyError):
                return None
    if group_part:
        if group_part.isdigit():
            gid = int(group_part)
        else:
            try:
                import grp

                gid = grp.getgrnam(group_part).gr_gid
            except (ImportError, KeyError):
                return None
    if uid == -1 and gid == -1:
        return None
    return (uid, gid)


def select_volume_root(
    volume_roots: dict[str, Path],
    *,
    preferred_volume: Optional[str] = None,
    default_volume: Optional[str] = None,
    required_bytes: int = 0,
    reserve_bytes: int = DEFAULT_VOLUME_RESERVE_BYTES,
) -> Optional[tuple[str, Path]]:
    """Choose a volume root: explicit -> default with headroom -> most available space."""
    if not volume_roots:
        return None
    if preferred_volume and preferred_volume in volume_roots:
        return preferred_volume, volume_roots[preferred_volume]

    existing: list[tuple[str, Path, int]] = []
    for name, root in volume_roots.items():
        probe = root if root.exists() else root.parent
        if not probe.exists():
            continue
        try:
            free_bytes = int(shutil.disk_usage(probe).free)
        except OSError:
            free_bytes = -1
        existing.append((name, root, free_bytes))

    if not existing:
        first_name = default_volume if default_volume in volume_roots else next(iter(volume_roots))
        return first_name, volume_roots[first_name]

    needed = max(0, int(required_bytes)) + max(0, int(reserve_bytes))
    if default_volume:
        for name, root, free_bytes in existing:
            if name == default_volume and free_bytes >= needed:
                return name, root

    # Fall back to whichever configured volume has the largest real free space.
    best_name, best_root, _ = max(existing, key=lambda item: item[2])
    return best_name, best_root


def resolve_volume_folder_routing(
    raw_target_folder: Optional[str],
    *,
    explicit_volume: Optional[str] = None,
    explicit_account: Optional[str] = None,
    volume_names: set[str],
    default_account: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Extract ``(volume, account, inner_folder)`` from plan routing fields.

    Supports both:
    - Plain folder ``影视/2026`` with optional ``explicit_volume``/``explicit_account``
    - Volume-qualified folder ``volume2/FogMaly/影视/2026`` (or ``volume2``)
    """
    folder = normalize_target_folder(raw_target_folder)
    volume = explicit_volume.strip() if isinstance(explicit_volume, str) and explicit_volume.strip() else None
    account = explicit_account.strip() if isinstance(explicit_account, str) and explicit_account.strip() else None
    if account and (not _ACCOUNT_NAME_RE.fullmatch(account) or account.startswith((".", "@", "#"))):
        account = None

    if folder:
        parts = folder.split("/")
        if volume is None and parts[0] in volume_names:
            volume = parts[0]
            rest = parts[1:]
            if rest and account is None and _ACCOUNT_NAME_RE.fullmatch(rest[0]):
                if not default_account or rest[0].casefold() == default_account.casefold():
                    account = rest[0]
                    rest = rest[1:]
            folder = "/".join(rest) if rest else None

    if account is None and default_account and _ACCOUNT_NAME_RE.fullmatch(default_account):
        account = default_account
    return volume, account, folder


def _apply_permissions(
    path: Path,
    *,
    mode: Optional[int],
    owner_ids: Optional[tuple[int, int]],
) -> None:
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    if owner_ids is not None and hasattr(os, "chown"):
        try:
            if not hasattr(os, "geteuid") or os.geteuid() == 0:
                os.chown(path, owner_ids[0], owner_ids[1])
        except OSError:
            pass


def _ensure_dirs_with_permissions(
    base_dir: Path,
    target_dir: Path,
    *,
    dir_mode: Optional[int],
    owner_ids: Optional[tuple[int, int]],
) -> None:
    rel = target_dir.relative_to(base_dir)
    current = base_dir
    if not current.exists():
        current.mkdir(parents=True, exist_ok=True)
        _apply_permissions(current, mode=dir_mode, owner_ids=owner_ids)
    for part in rel.parts:
        current = current / part
        created = not current.exists()
        current.mkdir(exist_ok=True)
        if created:
            _apply_permissions(current, mode=dir_mode, owner_ids=owner_ids)


def _try_reflink(source: Path, destination: Path) -> bool:
    """Attempt zero-copy Btrfs/XFS CoW clone (FICLONE) on Linux."""
    if os.name != "posix":
        return False
    try:
        import fcntl
    except ImportError:
        return False
    src_fd = -1
    dst_fd = -1
    try:
        src_fd = os.open(source, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
        dst_fd = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        fcntl.ioctl(dst_fd, _FICLONE, src_fd)
        return True
    except OSError:
        if dst_fd >= 0:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
        return False
    finally:
        if dst_fd >= 0:
            os.close(dst_fd)
        if src_fd >= 0:
            os.close(src_fd)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def file_into_account_volume(
    output_path: Path,
    target: VolumePlacementTarget,
    file_name: str,
) -> Optional[str]:
    """Publish a verified file into ``<volume_root>/<account>/<target_folder>/<file_name>``."""
    account = str(target.account or "").strip()
    if not account or not _ACCOUNT_NAME_RE.fullmatch(account) or account.startswith((".", "@", "#")):
        return None
    folder = normalize_target_folder(target.target_folder)
    safe_name = sanitize_library_filename(file_name)
    volume_root = target.volume_root.resolve()
    account_root = (volume_root / account).resolve()
    account_root.relative_to(volume_root)
    destination_dir = (account_root / folder).resolve() if folder else account_root
    destination_dir.relative_to(account_root)
    source = output_path.resolve()
    try:
        _ensure_dirs_with_permissions(
            account_root,
            destination_dir,
            dir_mode=target.dir_mode,
            owner_ids=target.owner_ids,
        )
    except OSError:
        return None

    suffix = Path(safe_name).suffix
    stem = safe_name[: len(safe_name) - len(suffix)] if suffix else safe_name
    mode = str(target.placement_mode or "move").strip().lower()
    for index in range(0, 10000):
        candidate = destination_dir / (safe_name if index == 0 else f"{stem} ({index}){suffix}")
        candidate.resolve().relative_to(account_root)
        if _same_file(candidate, source):
            _apply_permissions(candidate, mode=target.file_mode, owner_ids=target.owner_ids)
            return str(candidate)
        if candidate.exists() or candidate.is_symlink():
            continue
        if mode == "reflink":
            if _try_reflink(source, candidate):
                _apply_permissions(candidate, mode=target.file_mode, owner_ids=target.owner_ids)
                return str(candidate)
            # Fall back to safe atomic same-volume move instead of writable hardlink.
            mode = "move"
        if mode == "hardlink":
            try:
                os.link(source, candidate)
            except FileExistsError:
                continue
            except OSError:
                return None
            _apply_permissions(candidate, mode=target.file_mode, owner_ids=target.owner_ids)
            return str(candidate)
        # Default "move": atomic same-volume replace (no .cas space leak on File Station delete).
        _apply_permissions(source, mode=target.file_mode, owner_ids=target.owner_ids)
        try:
            os.replace(source, candidate)
        except OSError:
            return None
        return str(candidate)
    return None


def file_into_library(output_path: Path, output_dir: Path, file_name: str, target_folder: Optional[str]) -> Optional[str]:
    """Give a verified file a readable name under ``<output_dir>/library/<folder>/``.

    Returns the library path, or None when no folder was requested or the
    filesystem refused a hard link; the content-addressed copy is still valid
    then, so filing never turns a verified transfer into a failure.
    """
    folder = normalize_target_folder(target_folder)
    if folder is None:
        return None
    safe_name = sanitize_library_filename(file_name)
    root = (output_dir.resolve() / LIBRARY_DIRNAME).resolve()
    destination_dir = (root / folder).resolve()
    destination_dir.relative_to(root)
    source = output_path.resolve()
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    suffix = Path(safe_name).suffix
    stem = safe_name[: len(safe_name) - len(suffix)] if suffix else safe_name
    for index in range(0, 10000):
        candidate = destination_dir / (safe_name if index == 0 else f"{stem} ({index}){suffix}")
        candidate.resolve().relative_to(root)
        if _same_file(candidate, source):
            return str(candidate)
        if candidate.exists() or candidate.is_symlink():
            continue
        try:
            os.link(source, candidate)
        except FileExistsError:
            continue
        except OSError:
            return None
        return str(candidate)
    return None
