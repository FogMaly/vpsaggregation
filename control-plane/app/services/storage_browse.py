"""Read-only browsing of the NAS tree through a WebDAV connector.

The NAS exposes each volume's FogNAS root read-only at ``/<volume>/`` on the
same WebDAV server the connector already uses, so the tree is
volume -> account -> folders -> files. Listing reuses the connector's pinned,
egress-checked client and credentials; nothing here can write.
"""
from __future__ import annotations

import codecs
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from app.models.storage_connector import StorageConnectorCredentials, StorageConnectorKind, StorageConnectorORM
from app.services.storage_connector_data import StorageConnectorDataExecutor
from app.services.storage_connector_probe import StorageConnectorProbeError

MAX_PROPFIND_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_DEPTH = 32
_DAV = "{DAV:}"
_PROPFIND_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:propfind xmlns:d="DAV:"><d:prop>'
    b"<d:resourcetype/><d:getcontentlength/><d:getlastmodified/>"
    b"</d:prop></d:propfind>"
)
_FORBIDDEN_SEGMENT = re.compile(r"[\x00-\x1f\x7f\\]")
_ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_XML_ENCODING_RE = re.compile(rb'encoding=["\']([A-Za-z0-9._-]+)["\']', re.IGNORECASE)
_XML_FORBIDDEN_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class StorageBrowseError(Exception):
    """Base error; messages are safe to return to clients."""


class StorageBrowsePathError(StorageBrowseError):
    pass


class StorageBrowseForbiddenError(StorageBrowseError):
    pass


class StorageBrowseNotFoundError(StorageBrowseError):
    pass


class StorageBrowseUpstreamError(StorageBrowseError):
    pass


@dataclass(frozen=True)
class BrowseEntry:
    name: str
    is_dir: bool
    size_bytes: Optional[int]
    modified_at: Optional[datetime]


def configured_volumes(raw: str) -> list[str]:
    volumes = []
    for item in raw.split(","):
        name = item.strip()
        if name and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) and name not in volumes:
            volumes.append(name)
    return volumes


def visible_name(name: str) -> bool:
    """Hide internal stores (.cas), DSM metadata (@eaDir) and recycle bins."""
    return bool(name) and not name.startswith((".", "@", "#"))


def normalize_account_name(raw: Optional[str]) -> Optional[str]:
    value = str(raw or "").strip()
    if not value:
        return None
    if not visible_name(value) or not _ACCOUNT_NAME_RE.fullmatch(value):
        return None
    return value


def extract_account_scope(tags: Optional[str], default_account: str = "") -> Optional[str]:
    """Extract optional ``account:<name>`` tag from a device node, falling back to config."""
    for token in str(tags or "").split(","):
        cleaned = token.strip()
        lower = cleaned.lower()
        if lower.startswith("account:"):
            candidate = normalize_account_name(cleaned.split(":", 1)[1])
            if candidate:
                return candidate
    return normalize_account_name(default_account)


def enforce_account_scope(segments: list[str], allowed_account: Optional[str]) -> None:
    """Restrict non-admin browsing to a single account directory when configured."""
    if not allowed_account or len(segments) < 2:
        return
    if segments[1].casefold() != allowed_account.casefold():
        raise StorageBrowseForbiddenError("access to this account folder is forbidden")


def normalize_browse_path(path: Optional[str], volumes: list[str]) -> list[str]:
    segments = [part for part in (path or "").replace("\\", "/").split("/") if part]
    if len(segments) > MAX_DEPTH:
        raise StorageBrowsePathError("path is too deep")
    for part in segments:
        if part in {".", ".."} or _FORBIDDEN_SEGMENT.search(part) or not visible_name(part) or len(part) > 255:
            raise StorageBrowsePathError("path contains an invalid segment")
    if segments and segments[0] not in volumes:
        raise StorageBrowseNotFoundError("volume not found")
    return segments


def _endpoint_prefix_segments(connector: StorageConnectorORM, parsed_path: str) -> list[str]:
    """Preserve a reverse-proxy path prefix on endpoint_url unless it equals base_path."""
    endpoint_segments = [part for part in parsed_path.split("/") if part]
    if not endpoint_segments:
        return []
    base_segments = [part for part in (connector.base_path or "").replace("\\", "/").split("/") if part]
    if base_segments and endpoint_segments == base_segments:
        return []
    if base_segments and len(endpoint_segments) > len(base_segments) and endpoint_segments[-len(base_segments):] == base_segments:
        return endpoint_segments[:-len(base_segments)]
    return endpoint_segments


def browse_url(connector: StorageConnectorORM, segments: list[str]) -> str:
    """URL of a collection at the WebDAV server root (preserving any proxy prefix)."""
    parsed = urlsplit(connector.endpoint_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise StorageBrowseUpstreamError("storage connector is misconfigured")
    prefix = _endpoint_prefix_segments(connector, parsed.path)
    full_segments = [*prefix, *segments]
    path = "/" + "".join(quote(part, safe="") + "/" for part in full_segments)
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _parse_modified(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _decode_xml_safely(body: bytes) -> str:
    """Decode XML respecting BOM/declaration, then reject DOCTYPE/ENTITY across the full text."""
    if not body:
        raise StorageBrowseUpstreamError("storage listing was malformed")
    encoding: Optional[str] = None
    if body.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif body.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif len(body) >= 4 and body[0] == 0 and body[2] == 0:
        encoding = "utf-16-be"
    elif len(body) >= 4 and body[1] == 0 and body[3] == 0:
        encoding = "utf-16-le"
    else:
        match = _XML_ENCODING_RE.search(body[:256])
        if match:
            declared = match.group(1).decode("ascii", errors="ignore").strip().lower()
            try:
                codecs.lookup(declared)
                encoding = declared
            except LookupError:
                raise StorageBrowseUpstreamError("storage listing was malformed") from None
        else:
            encoding = "utf-8"
    try:
        text = body.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        raise StorageBrowseUpstreamError("storage listing was malformed") from None
    if _XML_FORBIDDEN_RE.search(text):
        raise StorageBrowseUpstreamError("storage listing was malformed")
    return text


def _href_to_path(href: str) -> str:
    if "://" in href:
        raw_path = urlsplit(href).path
    else:
        raw_path = href
    return unicodedata.normalize("NFC", unquote(raw_path)).rstrip("/")


def parse_propfind(body: bytes, request_path: str) -> list[BrowseEntry]:
    xml_text = _decode_xml_safely(body)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        raise StorageBrowseUpstreamError("storage listing was malformed") from None
    own_path = unicodedata.normalize("NFC", unquote(request_path)).rstrip("/")
    entries: dict[str, BrowseEntry] = {}
    for response in root.iter(f"{_DAV}response"):
        href = response.findtext(f"{_DAV}href") or ""
        href_path = _href_to_path(href)
        if not href_path or href_path == own_path:
            continue
        parent, _, name = href_path.rpartition("/")
        if parent != own_path or not visible_name(name):
            continue
        is_dir = False
        size: Optional[int] = None
        modified: Optional[datetime] = None
        for propstat in response.iter(f"{_DAV}propstat"):
            status_text = propstat.findtext(f"{_DAV}status") or ""
            if " 200 " not in f"{status_text} ":
                continue
            prop = propstat.find(f"{_DAV}prop")
            if prop is None:
                continue
            if prop.find(f"{_DAV}resourcetype/{_DAV}collection") is not None:
                is_dir = True
            if size is None:
                raw_size = (prop.findtext(f"{_DAV}getcontentlength") or "").strip()
                if raw_size.isdigit():
                    size = int(raw_size)
            if modified is None:
                modified = _parse_modified(prop.findtext(f"{_DAV}getlastmodified"))
        if is_dir:
            size = None
        entries[name] = BrowseEntry(name=name, is_dir=is_dir, size_bytes=size, modified_at=modified)
        if len(entries) > MAX_ENTRIES:
            raise StorageBrowseUpstreamError("directory has too many entries to list")
    return sorted(entries.values(), key=lambda item: (not item.is_dir, item.name.casefold()))


async def list_directory(
    executor: StorageConnectorDataExecutor,
    connector: StorageConnectorORM,
    credentials: StorageConnectorCredentials,
    segments: list[str],
    *,
    allowed_account: Optional[str] = None,
) -> list[BrowseEntry]:
    if not connector.enabled or connector.kind != StorageConnectorKind.WEBDAV.value:
        raise StorageBrowseUpstreamError("storage connector is unavailable")
    enforce_account_scope(segments, allowed_account)
    url = browse_url(connector, segments)
    try:
        client, target, headers = await executor.prepare_request(
            connector,
            credentials,
            method="PROPFIND",
            url=url,
            payload_hash="UNSIGNED-PAYLOAD",
        )
    except StorageConnectorProbeError:
        raise StorageBrowseUpstreamError("storage is unreachable") from None
    request_headers = {
        "Accept": "application/xml",
        "Content-Type": "application/xml; charset=utf-8",
        "Depth": "1",
        "User-Agent": "vpsaggregation-control-plane/storage-browse-v1",
        **headers,
    }
    request_headers.setdefault("Host", target.host_header)
    try:
        async with client:
            async with client.stream(
                "PROPFIND",
                target.url,
                headers=request_headers,
                content=_PROPFIND_BODY,
                extensions={"sni_hostname": target.sni_hostname},
            ) as response:
                if response.status_code == 404:
                    raise StorageBrowseNotFoundError("folder not found")
                if response.status_code != 207:
                    raise StorageBrowseUpstreamError(f"storage returned HTTP {response.status_code}")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_PROPFIND_BYTES:
                        raise StorageBrowseUpstreamError("directory listing is too large")
    except StorageBrowseError:
        raise
    except httpx.TimeoutException:
        raise StorageBrowseUpstreamError("storage request timed out") from None
    except httpx.RequestError:
        raise StorageBrowseUpstreamError("storage is unreachable") from None
    entries = parse_propfind(bytes(body), urlsplit(url).path)
    if allowed_account and len(segments) == 1:
        entries = [item for item in entries if item.name.casefold() == allowed_account.casefold()]
    return entries
