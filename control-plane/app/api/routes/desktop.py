"""Desktop Cloud Drive & Interconnected Device Mesh API routes.

These endpoints serve end-user desktop apps (Windows / macOS) and intentionally
hide backend overseas relay/provider infrastructure:
- Only registered end-user devices (NAS, Windows, macOS, desktop consumers) are
  exposed under `/api/desktop/devices`.
- `/api/desktop/files` returns accessible cloud manifests without exposing
  individual relay provider IDs.
- `/api/desktop/dispatch` creates a real control-plane transfer request/plan
  with GB-safe automatic TTL scaling.
- `/api/desktop/traffic` aggregates real transfer reports over recent days.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import posixpath
import re
import secrets
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Literal, Optional
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.data_endpoint_policy import is_authorized_provider_endpoint_for_node
from app.agent.library_path import TargetFolderError, normalize_target_folder
from app.agent.transfer_auth import TransferTokenError, issue_upload_token, verify_transfer_token
from app.api.routes.transfers import (
    TransferRoutePrincipal,
    get_transfer_service,
    require_admin_or_direct_node,
)
from app.agent.data_endpoint_policy import has_reverse_relay_path, is_reverse_relay_endpoint, reverse_relay_base
from app.core.config import settings
from app.core.db import get_db
from app.core.enums import NodeStatus
from app.core.file_access_policy import FileAccessPolicyError, parse_allowed_file_principals
from app.core.node_credentials import NodeCredentialManager
from app.core.node_egress_policy import node_egress_rejection
from app.core.node_tier_policy import is_premium_node, parse_node_tier_policy
from app.core.principal import NodePrincipal
from app.core.rbac import PERMISSION_TRANSFER_READ, PERMISSION_TRANSFER_WRITE
from app.core.transfer_events import transfer_event_bus
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import FileManifestORM, ProviderInventoryORM
from app.models.node import NodeORM
from app.models.resource_pool import NodeCapabilityORM, ResourcePoolMemberORM, ResourcePoolORM
from app.models.transfer import TransferReportORM, TransferRequestCreate, TransferRequestORM
from app.core.storage_credentials import StorageCredentialCipher, StorageCredentialError
from app.models.storage_connector import StorageConnectorKind
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.storage_connector_repo import StorageConnectorRepository
from app.services.storage_browse import (
    StorageBrowseError,
    StorageBrowseForbiddenError,
    StorageBrowseNotFoundError,
    StorageBrowsePathError,
    configured_volumes,
    enforce_account_scope,
    extract_account_scope,
    list_directory,
    normalize_browse_path,
)
from app.services.storage_connector_data import StorageConnectorDataExecutor
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.landing_repo import FileLandingRepository
from app.repositories.node_repo import NodeRepository
from app.services.desktop_upload_service import (
    DesktopUploadError,
    desktop_upload_store,
    normalize_content_hash,
)
from app.services.relay_v2_service import (
    RelayV2ProviderBinding,
    relay_v2_init_locks,
    relay_v2_probe_cache,
    relay_v2_store,
    relay_v2_ttl_seconds,
)
from app.models.landing import FileLandingORM
from app.services.file_service import FileService
from app.services.transfer_service import TransferService

router = APIRouter(prefix="/desktop", tags=["desktop"])

_HEARTBEAT_ONLINE_WINDOW_SECONDS = 300
_MIN_DISPATCH_TTL_SECONDS = 3600
_MAX_DISPATCH_TTL_SECONDS = 24 * 3600
_CONSERVATIVE_FLOOR_BYTES_PER_SEC = 256 * 1024  # 256 KiB/s floor for GB-scale TTL
_RELAY_RELEASE_SHA256 = "f" * 64
_RELAY_STARTED_AT_UNIX = max(1, int(time.time()))
_BLOB_STREAM_CHUNK_BYTES = 256 * 1024


class DesktopDeviceItem(BaseModel):
    node_id: str
    name: str
    kind: Literal["nas", "windows", "macos", "linux"]
    online: bool
    is_current_device: bool
    is_default_target: bool
    storage_free_gb: Optional[float] = None
    storage_total_gb: Optional[float] = None
    last_seen_at: str


_IN_FLIGHT_REQUEST_STATUSES = ("pending", "planned", "running")


class DesktopFileItem(BaseModel):
    content_hash: str
    file_name: str
    size_bytes: int
    updated_at: str
    stored_on_label: str
    category: Literal["archive", "video", "document", "other"]
    available: bool = True
    # 入库确认: true only when a storage device reported a verified full copy.
    landed: bool = False
    landed_node_id: Optional[str] = None
    landed_at: Optional[str] = None
    library_path: Optional[str] = None


class DesktopFileLanding(BaseModel):
    node_id: str
    device_name: str
    storage_node: bool
    size_bytes: int
    verification: str
    stored_path: Optional[str] = None
    library_path: Optional[str] = None
    target_folder: Optional[str] = None
    landed_at: str
    plan_id: str
    request_id: str


class DesktopFileLandingResponse(BaseModel):
    content_hash: str
    file_name: str
    landed: bool
    landings: list[DesktopFileLanding]
    pending_request_ids: list[str] = Field(default_factory=list)


class DesktopDispatchRequest(BaseModel):
    content_hash: str = Field(..., min_length=16, max_length=128)
    target_node_id: Optional[str] = Field(default=None, max_length=64)
    # Readable folder on the target NAS, e.g. "影视/2026"; validated like TransferRequestCreate.
    target_folder: Optional[str] = Field(default=None, max_length=255)
    auto_plan: bool = True

    @field_validator("target_folder", mode="before")
    @classmethod
    def _normalize_target_folder(cls, value):
        try:
            return normalize_target_folder(value)
        except TargetFolderError as exc:
            raise ValueError(str(exc)) from exc


class DesktopDispatchResponse(BaseModel):
    request_id: str
    plan_id: Optional[str] = None
    target_node_id: str
    content_hash: str
    file_name: str
    size_bytes: int
    status: str
    target_folder: Optional[str] = None


class DesktopTrafficDay(BaseModel):
    date: str
    label: str
    bytes: int
    gb: float
    transfers: int
    avg_mbps: float


class DesktopTrafficResponse(BaseModel):
    days: int
    total_bytes: int
    total_gb: float
    total_transfers: int
    avg_mbps: float
    online_devices: int
    total_devices: int
    daily: list[DesktopTrafficDay]


def _csv_tokens(raw: Optional[str]) -> set[str]:
    if not raw:
        return set()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


_NAS_VENDOR_TOKENS = ("synology", "sa6400", "dsm", "qnap", "truenas", "unraid")
_DESKTOP_OS_TOKENS = ("windows", "win32", "win64", "macos", "darwin", "macbook", "osx")
_RELAY_POOL_ID = "pool-desktop-upload-relay"


def _is_nas_node(node: NodeORM) -> bool:
    tags = _csv_tokens(node.tags)
    roles = _csv_tokens(node.roles)
    role = str(node.role or "").strip().lower()
    os_text = str(node.os_name or "").lower()
    # Never misclassify Windows/macOS/desktop clients (e.g. "FogNAS-PC") as a NAS
    if "desktop" in tags or any(tok in os_text for tok in _DESKTOP_OS_TOKENS):
        return False
    if role == "nas" or "nas" in roles or "nas" in tags:
        return True
    haystack = " ".join(
        [
            str(node.node_id or ""),
            str(node.name or ""),
            str(node.tags or ""),
            os_text,
        ]
    ).lower()
    if any(tok in haystack for tok in _NAS_VENDOR_TOKENS):
        return True
    # Match standalone word "nas" (not inside "fognas")
    return bool(re.search(r"(?<![a-z0-9])nas(?![a-z0-9])", haystack))


def _is_user_device(node: NodeORM, *, caller_node_id: Optional[str] = None) -> bool:
    """Return True only for end-user devices (NAS / Win / Mac / consumer), never relay VPSes."""
    if caller_node_id and node.node_id == caller_node_id:
        return True
    role = str(node.role or "").strip().lower()
    roles = _csv_tokens(node.roles)
    tags = _csv_tokens(node.tags)
    caps = _csv_tokens(node.capabilities)

    if _is_nas_node(node):
        return True
    if "desktop" in tags or "consumer" in roles or role == "consumer":
        return True
    if "http_range_consumer" in caps and "provider" not in roles and role != "provider":
        return True
    return False


def _infer_device_kind(node: NodeORM) -> Literal["nas", "windows", "macos", "linux"]:
    if _is_nas_node(node):
        return "nas"
    text = f"{node.os_name or ''} {node.tags or ''} {node.node_id or ''}".lower()
    if any(tok in text for tok in ("darwin", "macos", "macbook", "osx", "-mac-")):
        return "macos"
    if any(tok in text for tok in ("windows", "win32", "win64", "-win-")):
        return "windows"
    return "linux"


def _infer_category(file_name: str) -> Literal["archive", "video", "document", "other"]:
    lower = file_name.lower()
    if lower.endswith((".zip", ".rar", ".7z", ".tar", ".gz", ".bin", ".iso")):
        return "archive"
    if lower.endswith((".mp4", ".mkv", ".mov", ".avi", ".webm")):
        return "video"
    if lower.endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".md", ".txt", ".ppt", ".pptx")):
        return "document"
    return "other"


def _node_is_online(node: NodeORM, now: datetime) -> bool:
    raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
    if raw_status != NodeStatus.ACTIVE.value:
        return False
    if node.last_heartbeat_at is None:
        return True
    return (now - node.last_heartbeat_at).total_seconds() <= _HEARTBEAT_ONLINE_WINDOW_SECONDS


def _format_last_seen(node: NodeORM, *, online: bool, is_current: bool, now: datetime) -> str:
    if is_current:
        return "当前设备"
    if online:
        return "实时在线"
    if node.last_heartbeat_at is None:
        return "离线"
    delta_min = max(1, int((now - node.last_heartbeat_at).total_seconds() // 60))
    if delta_min < 60:
        return f"{delta_min} 分钟前离线"
    delta_hr = delta_min // 60
    if delta_hr < 24:
        return f"{delta_hr} 小时前离线"
    return f"{delta_hr // 24} 天前离线"


def _manifest_accessible_to_node(manifest: FileManifestORM, node_id: str) -> bool:
    try:
        allowed = set(parse_allowed_file_principals(manifest.allowed_principals_json or "[]"))
    except FileAccessPolicyError:
        return False
    if not allowed:
        return True
    principal_id = f"node:{node_id}"
    return (
        principal_id in allowed
        or node_id in allowed
        or "*" in allowed
        or str(manifest.owner_principal or "") == principal_id
    )


def _auto_ttl_seconds(size_bytes: int) -> int:
    if size_bytes <= 0:
        return _MIN_DISPATCH_TTL_SECONDS
    estimated = math.ceil(size_bytes / _CONSERVATIVE_FLOOR_BYTES_PER_SEC)
    return max(_MIN_DISPATCH_TTL_SECONDS, min(_MAX_DISPATCH_TTL_SECONDS, estimated))


def _serialize_devices(
    nodes: list[NodeORM],
    *,
    caller_node_id: Optional[str],
    now: datetime,
    storage_caps_by_node: Optional[dict[str, list[NodeCapabilityORM]]] = None,
) -> list[DesktopDeviceItem]:
    user_nodes = [n for n in nodes if _is_user_device(n, caller_node_id=caller_node_id)]
    # Sort deterministically BEFORE selecting default target so DB scan order never causes drift
    user_nodes.sort(
        key=lambda n: (
            0 if _is_nas_node(n) else 1,
            0 if _node_is_online(n, now) else 1,
            str(n.node_id or "").lower(),
        )
    )
    default_node_id: Optional[str] = None
    for candidate in user_nodes:
        if _is_nas_node(candidate):
            default_node_id = candidate.node_id
            break
    if default_node_id is None and user_nodes:
        default_node_id = user_nodes[0].node_id

    items: list[DesktopDeviceItem] = []
    for node in user_nodes:
        online = _node_is_online(node, now)
        is_current = Boolean(caller_node_id and node.node_id == caller_node_id)
        total_gb: Optional[float] = None
        free_gb: Optional[float] = None
        node_caps = (storage_caps_by_node or {}).get(node.node_id, [])
        vol_caps = [c for c in node_caps if str(c.capability_key or "").strip().lower() != "root"]
        active_caps = vol_caps or node_caps
        cap_totals = [
            _capability_gib_to_bytes(c.capacity_value, c.unit)
            for c in active_caps
            if c.capacity_value is not None
        ]
        cap_avails = [
            _capability_gib_to_bytes(c.available_value, c.unit)
            for c in active_caps
            if c.available_value is not None
        ]
        valid_totals = [v for v in cap_totals if v is not None]
        valid_avails = [v for v in cap_avails if v is not None]
        if valid_totals:
            total_gb = round(sum(valid_totals) / (1024**3), 2)
        elif node.disk_total_gb is not None:
            total_gb = round(float(node.disk_total_gb), 2)
        if valid_avails:
            free_gb = round(sum(valid_avails) / (1024**3), 2)
        elif total_gb is not None and node.disk_used_pct is not None:
            free_ratio = max(0.0, min(1.0, (100.0 - float(node.disk_used_pct)) / 100.0))
            free_gb = round(total_gb * free_ratio, 2)
        items.append(
            DesktopDeviceItem(
                node_id=node.node_id,
                name=node.name or node.node_id,
                kind=_infer_device_kind(node),
                online=online,
                is_current_device=is_current,
                is_default_target=(node.node_id == default_node_id),
                storage_free_gb=free_gb,
                storage_total_gb=total_gb,
                last_seen_at=_format_last_seen(node, online=online, is_current=is_current, now=now),
            )
        )

    # Sort: default NAS first, then current device, then online devices, then name
    items.sort(
        key=lambda d: (
            0 if d.is_default_target else 1,
            0 if d.is_current_device else 1,
            0 if d.online else 1,
            d.name.lower(),
        )
    )
    return items


def Boolean(value: Any) -> bool:
    return bool(value)


async def _fetch_all_nodes(session: AsyncSession, limit: int = 500) -> list[NodeORM]:
    result = await session.execute(select(NodeORM).limit(limit))
    return list(result.scalars().all())


def _require_desktop_v1_route() -> None:
    """Route dependency: the desktop v1 transfer path (provider staging uploads, download-plan
    dispatch, CP blob relay) is retired; relay-v2 uploads and fetches replace it."""
    if not _desktop_upload_v1_enabled():
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="desktop_v1_disabled: use /api/desktop/relay-v2/init (upload) or /api/desktop/relay-v2/fetch (download)",
        )


@router.get("/devices", response_model=list[DesktopDeviceItem])
async def list_desktop_devices(
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """List registered user devices (NAS / Windows / macOS) without exposing relay VPSes."""
    caller_node_id = str(principal.node_id) if isinstance(principal, NodePrincipal) else None
    nodes = await _fetch_all_nodes(session, limit=500)
    user_node_ids = [n.node_id for n in nodes if _is_user_device(n, caller_node_id=caller_node_id)]
    storage_caps = await _fetch_storage_capabilities_by_node(session, user_node_ids)
    return _serialize_devices(
        nodes,
        caller_node_id=caller_node_id,
        now=datetime.utcnow(),
        storage_caps_by_node=storage_caps,
    )


@router.get("/files", response_model=list[DesktopFileItem])
async def list_desktop_files(
    q: Optional[str] = Query(None, max_length=128),
    limit: int = Query(100, ge=1, le=500),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """List accessible cloud drive files without exposing backend relay provider IDs."""
    caller_node_id = str(principal.node_id) if isinstance(principal, NodePrincipal) else None
    manifest_repo = FileManifestRepository(session)
    manifests = await manifest_repo.search_manifests(query=q, limit=limit)
    nodes = await _fetch_all_nodes(session, limit=500)
    devices = _serialize_devices(nodes, caller_node_id=caller_node_id, now=datetime.utcnow())
    default_storage_label = next((d.name for d in devices if d.is_default_target), "群晖 NAS")

    # Check which content hashes currently have at least one available replica
    hashes = [m.content_hash for m in manifests]
    available_hashes: set[str] = set()
    if hashes:
        stmt = (
            select(ProviderInventoryORM.content_hash)
            .where(
                ProviderInventoryORM.content_hash.in_(hashes),
                ProviderInventoryORM.status == "available",
            )
            .distinct()
        )
        res = await session.execute(stmt)
        available_hashes = {row[0] for row in res.all() if row[0]}
    landings = await FileLandingRepository(session).latest_storage_landings(hashes)
    device_names = {d.node_id: d.name for d in devices}

    items: list[DesktopFileItem] = []
    for manifest in manifests:
        if caller_node_id and not _manifest_accessible_to_node(manifest, caller_node_id):
            continue
        file_name = (manifest.file_name or manifest.content_hash.replace(":", "_")).strip()
        landing = landings.get(manifest.content_hash)
        items.append(
            DesktopFileItem(
                content_hash=manifest.content_hash,
                file_name=file_name,
                size_bytes=int(manifest.size_bytes),
                updated_at=(manifest.updated_at or manifest.created_at).isoformat() + "Z",
                stored_on_label=(
                    device_names.get(landing.node_id, landing.node_id) if landing else default_storage_label
                ),
                category=_infer_category(file_name),
                # Downloads are relay-v2 fetches from a storage landing; v1 replicas no longer serve.
                available=landing is not None,
                landed=landing is not None,
                landed_node_id=landing.node_id if landing else None,
                landed_at=landing.landed_at.isoformat() + "Z" if landing else None,
                library_path=landing.library_path if landing else None,
            )
        )
    return items


class DesktopStorageEntry(BaseModel):
    name: str
    path: str
    kind: Literal["volume", "dir", "file"]
    size_bytes: Optional[int] = None
    modified_at: Optional[str] = None
    capacity_total_bytes: Optional[int] = None
    capacity_available_bytes: Optional[int] = None


class DesktopStorageListing(BaseModel):
    path: str
    parent: Optional[str] = None
    entries: list[DesktopStorageEntry]


async def _browse_connector(session: AsyncSession):
    repo = StorageConnectorRepository(session)
    if settings.storage.browse_connector_id:
        connector = await repo.get_by_connector_id(settings.storage.browse_connector_id)
        return connector if connector is not None and connector.enabled else None
    connectors = await repo.list_connectors(kind=StorageConnectorKind.WEBDAV.value, enabled=True, limit=1)
    return connectors[0] if connectors else None


async def _require_desktop_user_device(
    session: AsyncSession,
    principal: TransferRoutePrincipal,
    *,
    action_description: str = "access NAS storage",
) -> Optional[NodeORM]:
    """Allow only admin principals or registered user devices (block overseas provider VPS tokens)."""
    if not isinstance(principal, NodePrincipal) or principal.is_admin or not principal.node_id:
        return None
    caller_node_id = str(principal.node_id)
    node = await NodeRepository(session).get_by_node_id(caller_node_id)
    if node is None or not _is_user_device(node, caller_node_id=None):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Only registered desktop/NAS user devices may {action_description}",
        )
    return node


def _capability_gib_to_bytes(value: Optional[float], unit: Optional[str]) -> Optional[int]:
    if value is None or not math.isfinite(float(value)) or float(value) < 0:
        return None
    unit_norm = str(unit or "GiB").strip().lower()
    if unit_norm in {"gib", "gb"}:
        return int(round(float(value) * (1024**3)))
    if unit_norm in {"mib", "mb"}:
        return int(round(float(value) * (1024**2)))
    if unit_norm in {"bytes", "b"}:
        return int(round(float(value)))
    return int(round(float(value) * (1024**3)))


async def _fetch_storage_capabilities_by_node(
    session: AsyncSession,
    node_ids: list[str],
) -> dict[str, list[NodeCapabilityORM]]:
    if not node_ids:
        return {}
    try:
        stmt = select(NodeCapabilityORM).where(
            NodeCapabilityORM.node_id.in_(node_ids),
            NodeCapabilityORM.capability_type == "storage",
            NodeCapabilityORM.enabled.is_(True),
        )
        rows = list((await session.execute(stmt)).scalars().all())
    except Exception:
        return {}
    grouped: dict[str, list[NodeCapabilityORM]] = {}
    for row in rows:
        grouped.setdefault(row.node_id, []).append(row)
    return grouped


async def _fetch_nas_volume_capacities(
    session: AsyncSession,
    volumes: list[str],
) -> dict[str, tuple[Optional[int], Optional[int]]]:
    nodes = await _fetch_all_nodes(session, limit=500)
    nas_ids = [n.node_id for n in nodes if _is_nas_node(n)]
    if not nas_ids:
        return {}
    caps_by_node = await _fetch_storage_capabilities_by_node(session, nas_ids)
    volume_set = set(volumes)
    result: dict[str, tuple[Optional[int], Optional[int]]] = {}
    for nas_id in nas_ids:
        for cap in caps_by_node.get(nas_id, []):
            key = str(cap.capability_key or "").strip()
            if key in volume_set and key not in result:
                total_b = _capability_gib_to_bytes(cap.capacity_value, cap.unit)
                avail_b = _capability_gib_to_bytes(cap.available_value, cap.unit)
                if total_b is not None or avail_b is not None:
                    result[key] = (total_b, avail_b)
    return result


@router.get("/storage/browse", response_model=DesktopStorageListing)
async def browse_desktop_storage(
    path: Optional[str] = Query(None, max_length=4096),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Read-only NAS tree: volume -> account -> folders -> files, listed live from the NAS."""
    caller_node = await _require_desktop_user_device(
        session, principal, action_description="browse NAS storage"
    )
    allowed_account = (
        extract_account_scope(caller_node.tags, settings.storage.browse_default_account)
        if caller_node is not None
        else None
    )
    volumes = configured_volumes(settings.storage.browse_volumes)
    try:
        segments = normalize_browse_path(path, volumes)
        enforce_account_scope(segments, allowed_account)
    except StorageBrowseForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    except StorageBrowsePathError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    except StorageBrowseNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    if not segments:
        vol_caps = await _fetch_nas_volume_capacities(session, volumes)
        return DesktopStorageListing(
            path="",
            parent=None,
            entries=[
                DesktopStorageEntry(
                    name=volume,
                    path=volume,
                    kind="volume",
                    capacity_total_bytes=vol_caps.get(volume, (None, None))[0],
                    capacity_available_bytes=vol_caps.get(volume, (None, None))[1],
                )
                for volume in volumes
            ],
        )

    connector = await _browse_connector(session)
    if connector is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="NAS storage connector is not configured")
    try:
        credentials = StorageCredentialCipher().decrypt(connector.credentials_encrypted)
    except StorageCredentialError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="NAS storage credentials are unavailable") from None
    executor = StorageConnectorDataExecutor(timeout_seconds=max(20.0, settings.storage.connector_timeout_seconds))
    try:
        entries = await list_directory(
            executor,
            connector,
            credentials,
            segments,
            allowed_account=allowed_account,
        )
    except StorageBrowseForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    except StorageBrowseNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    except StorageBrowseError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from None

    current = "/".join(segments)
    return DesktopStorageListing(
        path=current,
        parent="/".join(segments[:-1]),
        entries=[
            DesktopStorageEntry(
                name=entry.name,
                path=f"{current}/{entry.name}",
                kind="dir" if entry.is_dir else "file",
                size_bytes=entry.size_bytes,
                modified_at=entry.modified_at.isoformat().replace("+00:00", "Z") if entry.modified_at else None,
            )
            for entry in entries
        ],
    )


@router.get("/files/{content_hash}/landing", response_model=DesktopFileLandingResponse)
async def get_desktop_file_landing(
    content_hash: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """入库确认: where verified full copies of a file live, plus transfers still in flight."""
    caller_node_id = str(principal.node_id) if isinstance(principal, NodePrincipal) else None
    manifest = await FileManifestRepository(session).get_by_content_hash(content_hash.strip())
    if manifest is None or (caller_node_id and not _manifest_accessible_to_node(manifest, caller_node_id)):
        # Same answer for "missing" and "not yours" so hashes cannot be probed.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File {content_hash} not found")

    nodes = await _fetch_all_nodes(session, limit=500)
    devices = _serialize_devices(nodes, caller_node_id=caller_node_id, now=datetime.utcnow())
    device_names = {d.node_id: d.name for d in devices}
    rows = await FileLandingRepository(session).list_for_content(manifest.content_hash)
    if caller_node_id:
        # A device sees landings on user devices only, never relay VPS paths.
        rows = [row for row in rows if row.node_id in device_names]
    landings = [
        DesktopFileLanding(
            node_id=row.node_id,
            device_name=device_names.get(row.node_id, row.node_id),
            storage_node=bool(row.storage_node),
            size_bytes=int(row.size_bytes),
            verification=row.verification,
            stored_path=None if caller_node_id else row.stored_path,
            library_path=row.library_path,
            target_folder=row.target_folder,
            landed_at=row.landed_at.isoformat() + "Z",
            plan_id=row.plan_id,
            request_id=row.request_id,
        )
        for row in rows
    ]
    pending_stmt = (
        select(TransferRequestORM.request_id)
        .where(
            TransferRequestORM.content_hash == manifest.content_hash,
            TransferRequestORM.status.in_(_IN_FLIGHT_REQUEST_STATUSES),
        )
        .order_by(TransferRequestORM.created_at.desc())
        .limit(20)
    )
    if caller_node_id:
        pending_stmt = pending_stmt.where(TransferRequestORM.consumer_id.in_(list(device_names) or [caller_node_id]))
    pending = [row[0] for row in (await session.execute(pending_stmt)).all()]
    return DesktopFileLandingResponse(
        content_hash=manifest.content_hash,
        file_name=(manifest.file_name or manifest.content_hash).strip(),
        landed=any(item.storage_node for item in landings),
        landings=landings,
        pending_request_ids=pending,
    )


@router.post(
    "/dispatch",
    dependencies=[Depends(_require_desktop_v1_route)],
    response_model=DesktopDispatchResponse,
    status_code=status.HTTP_201_CREATED,
)
async def dispatch_desktop_transfer(
    payload: DesktopDispatchRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
    transfer_service: TransferService = Depends(get_transfer_service),
):
    """Create a real transfer request to download a file to self or push to a registered device."""
    caller_node_id = str(principal.node_id) if isinstance(principal, NodePrincipal) else None
    target_node_id = (payload.target_node_id or caller_node_id or "").strip()
    if not target_node_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="target_node_id is required when dispatching as administrator",
        )

    node_repo = NodeRepository(session)
    target_node = await node_repo.get_by_node_id(target_node_id)
    if target_node is None or not _is_user_device(target_node, caller_node_id=caller_node_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Registered user device {target_node_id} not found",
        )

    manifest_repo = FileManifestRepository(session)
    manifest = await manifest_repo.get_by_content_hash(payload.content_hash.strip())
    if manifest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File {payload.content_hash} not found",
        )

    if caller_node_id and not _manifest_accessible_to_node(manifest, caller_node_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This device does not have access to the requested file",
        )

    # Ensure target user device is granted access when dispatching across registered devices
    if not _manifest_accessible_to_node(manifest, target_node_id):
        file_service = FileService(
            manifest_repo,
            ProviderInventoryRepository(session),
            node_repo=node_repo,
        )
        try:
            await file_service.grant_node_access(
                manifest.content_hash,
                target_node_id,
                expected_trust_domain=manifest.trust_domain,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Failed to authorize target device {target_node_id}: {exc}",
            ) from None

    ttl_seconds = _auto_ttl_seconds(int(manifest.size_bytes))
    expires_at = datetime.utcnow() + timedelta(seconds=ttl_seconds)

    try:
        created = await transfer_service.create_request(
            TransferRequestCreate(
                consumer_id=target_node_id,
                content_hash=manifest.content_hash,
                requested_offset=0,
                requested_length=int(manifest.size_bytes),
                target_folder=payload.target_folder,
                expires_at=expires_at,
            ),
            auto_plan=payload.auto_plan,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None

    transfer_event_bus.notify("request_created", created.request_id)

    plan_id: Optional[str] = None
    try:
        plans = await transfer_service.list_plans_for_request(created.request_id, limit=1)
        if plans:
            plan_id = plans[0].plan_id
    except Exception:
        plan_id = None

    return DesktopDispatchResponse(
        request_id=created.request_id,
        plan_id=plan_id,
        target_node_id=target_node_id,
        content_hash=manifest.content_hash,
        file_name=manifest.file_name or manifest.content_hash,
        size_bytes=int(manifest.size_bytes),
        status=created.status,
        target_folder=payload.target_folder,
    )


@router.get("/traffic", response_model=DesktopTrafficResponse)
async def get_desktop_traffic(
    days: int = Query(7, ge=1, le=30),
    tz_offset_minutes: int = Query(480, ge=-720, le=840),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Aggregate real transfer report traffic across the last N local days (default UTC+8)."""
    caller_node_id = str(principal.node_id) if isinstance(principal, NodePrincipal) else None
    now_utc = datetime.utcnow()
    tz_delta = timedelta(minutes=tz_offset_minutes)
    now_local = now_utc + tz_delta
    today_local = now_local.date()
    start_date_local = today_local - timedelta(days=days - 1)
    start_dt_utc = datetime(start_date_local.year, start_date_local.month, start_date_local.day) - tz_delta

    nodes = await _fetch_all_nodes(session, limit=500)
    devices = _serialize_devices(nodes, caller_node_id=caller_node_id, now=now_utc)
    user_device_ids = {d.node_id for d in devices}

    stmt = (
        select(TransferReportORM)
        .where(
            TransferReportORM.success.is_(True),
            TransferReportORM.created_at >= start_dt_utc,
        )
        .order_by(TransferReportORM.created_at.asc())
    )
    if user_device_ids:
        stmt = stmt.where(TransferReportORM.participant_id.in_(user_device_ids))
    result = await session.execute(stmt)
    reports = list(result.scalars().all())

    weekday_labels = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(days):
        day_val = start_date_local + timedelta(days=offset)
        key = day_val.isoformat()
        label = "今日" if day_val == today_local else weekday_labels[day_val.weekday()]
        buckets[key] = {"date": key, "label": label, "bytes": 0, "transfers": 0, "mbps_sum": 0.0, "mbps_count": 0}

    total_bytes = 0
    total_transfers = 0
    total_mbps_sum = 0.0
    total_mbps_count = 0

    for report in reports:
        day_key = (report.created_at + tz_delta).date().isoformat()
        b = int(report.bytes_transferred or 0)
        total_bytes += b
        total_transfers += 1
        if report.avg_mbps is not None and report.avg_mbps > 0:
            total_mbps_sum += float(report.avg_mbps)
            total_mbps_count += 1
        bucket = buckets.get(day_key)
        if bucket is not None:
            bucket["bytes"] += b
            bucket["transfers"] += 1
            if report.avg_mbps is not None and report.avg_mbps > 0:
                bucket["mbps_sum"] += float(report.avg_mbps)
                bucket["mbps_count"] += 1

    daily = [
        DesktopTrafficDay(
            date=item["date"],
            label=item["label"],
            bytes=item["bytes"],
            gb=round(item["bytes"] / (1024**3), 2),
            transfers=item["transfers"],
            avg_mbps=round(item["mbps_sum"] / item["mbps_count"], 2) if item["mbps_count"] else 0.0,
        )
        for item in buckets.values()
    ]

    return DesktopTrafficResponse(
        days=days,
        total_bytes=total_bytes,
        total_gb=round(total_bytes / (1024**3), 2),
        total_transfers=total_transfers,
        avg_mbps=round(total_mbps_sum / total_mbps_count, 2) if total_mbps_count else 0.0,
        online_devices=sum(1 for d in devices if d.online),
        total_devices=len(devices),
        daily=daily,
    )


class DesktopUploadInitRequest(BaseModel):
    file_name: str = Field(..., min_length=1, max_length=256)
    size_bytes: int = Field(..., ge=1)
    content_hash: str = Field(..., min_length=16, max_length=128)
    chunk_size: Optional[int] = Field(default=None, ge=256 * 1024, le=64 * 1024 * 1024)
    target_node_id: Optional[str] = Field(default=None, max_length=64)
    target_folder: Optional[str] = Field(default=None, max_length=255)
    auto_dispatch: bool = True
    cleanup_after_delivery: bool = True
    supports_multi_node: bool = False

    @field_validator("target_folder", mode="before")
    @classmethod
    def _normalize_upload_target_folder(cls, value):
        try:
            return normalize_target_folder(value)
        except TargetFolderError as exc:
            raise ValueError(str(exc)) from None


class DesktopUploadTargetSpec(BaseModel):
    lane_index: int
    upload_url_template: str
    chunk_indices: list[int]
    upload_token: str
    expires_at: str


class DesktopUploadInitResponse(BaseModel):
    upload_id: str
    file_name: str
    size_bytes: int
    content_hash: str
    chunk_size: int
    total_chunks: int
    uploaded_chunks: list[int]
    target_node_id: Optional[str] = None
    instant: bool = False
    status: str
    mode: Literal["multi_node", "single_relay"] = "single_relay"
    targets: list[DesktopUploadTargetSpec] = Field(default_factory=list)


class DesktopUploadChunkResponse(BaseModel):
    upload_id: str
    chunk_index: int
    bytes_written: int
    chunk_sha256: str
    uploaded_count: int
    total_chunks: int


class DesktopUploadCompleteResponse(BaseModel):
    upload_id: str
    content_hash: str
    file_name: str
    size_bytes: int
    status: str
    instant: bool = False
    dispatch: Optional[DesktopDispatchResponse] = None


def _resolve_public_base_url(request: Request) -> str:
    configured = str(getattr(settings.transfer, "desktop_upload_public_base_url", "") or "").strip()
    if configured:
        return configured.rstrip("/")
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if forwarded_proto and forwarded_host:
        return f"{forwarded_proto}://{forwarded_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _relay_node_id() -> str:
    return str(getattr(settings.transfer, "desktop_upload_relay_node_id", "fs-cp-upload-relay") or "fs-cp-upload-relay").strip()


async def _ensure_upload_relay_storage_pool(session: AsyncSession, relay_id: str) -> None:
    """Ensure the internal upload-relay node is an enabled member of a storage-authorizing pool."""
    pool_stmt = select(ResourcePoolORM).where(ResourcePoolORM.pool_id == _RELAY_POOL_ID)
    pool = (await session.execute(pool_stmt)).scalar_one_or_none()
    if pool is None:
        pool = ResourcePoolORM(
            pool_id=_RELAY_POOL_ID,
            name="Desktop Upload Relay Pool",
            pool_type="storage",
            description="Internal staging pool for desktop-to-NAS upload relay",
            enabled=True,
            scheduling_weight=100,
        )
        session.add(pool)
        await session.flush()
    else:
        pool.enabled = True
        pool.pool_type = "storage"

    member_stmt = select(ResourcePoolMemberORM).where(
        ResourcePoolMemberORM.pool_id == _RELAY_POOL_ID,
        ResourcePoolMemberORM.node_id == relay_id,
    )
    member = (await session.execute(member_stmt)).scalar_one_or_none()
    if member is None:
        member = ResourcePoolMemberORM(
            pool_id=_RELAY_POOL_ID,
            node_id=relay_id,
            priority=0,
            allocation_ratio=1.0,
            enabled=True,
        )
        session.add(member)
    else:
        member.enabled = True
        member.allocation_ratio = max(1.0, float(member.allocation_ratio or 0.0))


async def refresh_upload_relay_liveness(session: AsyncSession) -> dict[str, Any]:
    """Keep the internal upload relay healthy while blobs exist, and reap expired uploads."""
    cleanup_report = await asyncio.to_thread(desktop_upload_store.cleanup_expired)
    relay_id = _relay_node_id()
    now = datetime.utcnow()

    cleaned_blobs: list[str] = cleanup_report.get("cleaned_blobs", [])
    if cleaned_blobs:
        inv_stmt = select(ProviderInventoryORM).where(
            ProviderInventoryORM.provider_id == relay_id,
            ProviderInventoryORM.content_hash.in_(cleaned_blobs),
        )
        for row in (await session.execute(inv_stmt)).scalars().all():
            row.status = "unavailable"
            row.unavailable_reason = "expired_cleanup"
            row.unavailable_at = now

    refreshed = False
    if await asyncio.to_thread(desktop_upload_store.has_active_blobs):
        dp_stmt = select(NodeDataPlaneStatusORM).where(NodeDataPlaneStatusORM.node_id == relay_id)
        dp_row = (await session.execute(dp_stmt)).scalar_one_or_none()
        node = await NodeRepository(session).get_by_node_id(relay_id)
        if dp_row is not None and node is not None:
            dp_row.observed_at = now
            dp_row.server_received_at = now
            dp_row.reported_up = True
            dp_row.provider_status = "healthy"
            dp_row.provider_verified_up = True
            dp_row.provider_verified_at = now
            dp_row.stale_at = None
            dp_row.updated_at = now
            node.last_heartbeat_at = now
            node.status = NodeStatus.ACTIVE
            await _ensure_upload_relay_storage_pool(session, relay_id)
            refreshed = True

    await session.flush()
    return {
        "relay_refreshed": refreshed,
        "cleaned_sessions": cleanup_report.get("cleaned_sessions", 0),
        "cleaned_blobs": len(cleaned_blobs),
    }


async def _ensure_upload_relay_provider(
    session: AsyncSession,
    *,
    public_base_url: str,
    content_hash: str,
    ttl_seconds: int,
) -> str:
    """Ensure the internal upload-relay provider node, storage pool, liveness, and inventory exist."""
    now = datetime.utcnow()
    relay_id = _relay_node_id()
    cred = NodeCredentialManager().derive(relay_id, 1)
    pid = max(1, int(os.getpid()))

    node_repo = NodeRepository(session)
    node = await node_repo.get_by_node_id(relay_id)
    if node is None:
        node = NodeORM(
            node_id=relay_id,
            name="Control Plane Upload Relay",
            ip_address="127.0.0.1",
            role="internal_relay",
            roles="internal_relay",
            region="global-relay",
            tags="internal,upload-relay",
            capabilities="http_range_relay",
            status=NodeStatus.ACTIVE,
            access_token_hash=cred.token_hash,
            access_token_prefix=cred.token_prefix,
            access_token_version=cred.version,
            access_token_revoked_at=None,
            last_heartbeat_at=now,
        )
        session.add(node)
        await session.flush()
    else:
        node.role = "internal_relay"
        node.roles = "internal_relay"
        node.tags = "internal,upload-relay"
        node.status = NodeStatus.ACTIVE
        node.access_token_hash = cred.token_hash
        node.access_token_prefix = cred.token_prefix
        node.access_token_version = cred.version
        node.access_token_revoked_at = None
        node.last_heartbeat_at = now

    await _ensure_upload_relay_storage_pool(session, relay_id)

    dp_stmt = select(NodeDataPlaneStatusORM).where(NodeDataPlaneStatusORM.node_id == relay_id)
    dp_row = (await session.execute(dp_stmt)).scalar_one_or_none()
    if dp_row is None:
        dp_row = NodeDataPlaneStatusORM(
            node_id=relay_id,
            sequence=1,
            release_sha256=_RELAY_RELEASE_SHA256,
            process_id=pid,
            process_started_at_unix=_RELAY_STARTED_AT_UNIX,
            observed_at=now,
            server_received_at=now,
            modes_json='["provider"]',
            reported_up=True,
            provider_status="healthy",
            consumer_status="disabled",
            promotion_status="disabled",
            provider_verified_up=True,
            consumer_verified_up=False,
            promotion_verified_up=False,
            provider_verified_at=now,
            stale_at=None,
        )
        session.add(dp_row)
    else:
        dp_row.sequence = max(1, int(dp_row.sequence or 0))
        dp_row.release_sha256 = _RELAY_RELEASE_SHA256
        dp_row.process_id = pid
        dp_row.process_started_at_unix = _RELAY_STARTED_AT_UNIX
        dp_row.observed_at = now
        dp_row.server_received_at = now
        dp_row.reported_up = True
        dp_row.provider_status = "healthy"
        dp_row.provider_verified_up = True
        dp_row.provider_verified_at = now
        dp_row.stale_at = None

    endpoint_url = f"{public_base_url.rstrip('/')}/api/desktop/blob/{quote(content_hash, safe='')}"
    inv_stmt = select(ProviderInventoryORM).where(
        ProviderInventoryORM.provider_id == relay_id,
        ProviderInventoryORM.content_hash == content_hash,
    )
    inv = (await session.execute(inv_stmt)).scalar_one_or_none()
    expires_at = now + timedelta(seconds=ttl_seconds)
    if inv is None:
        inv = ProviderInventoryORM(
            inventory_id=f"inv_rel_{content_hash.split(':', 1)[-1][:16]}",
            provider_id=relay_id,
            content_hash=content_hash,
            protocols="http_range",
            endpoint_hint=endpoint_url,
            status="available",
            unavailable_reason=None,
            unavailable_at=None,
            declared_sequence=int(dp_row.sequence),
            declared_release_sha256=_RELAY_RELEASE_SHA256,
            declared_process_id=pid,
            declared_process_started_at_unix=_RELAY_STARTED_AT_UNIX,
            expires_at=expires_at,
        )
        session.add(inv)
    else:
        inv.endpoint_hint = endpoint_url
        inv.status = "available"
        inv.unavailable_reason = None
        inv.unavailable_at = None
        inv.declared_sequence = int(dp_row.sequence)
        inv.declared_release_sha256 = _RELAY_RELEASE_SHA256
        inv.declared_process_id = pid
        inv.declared_process_started_at_unix = _RELAY_STARTED_AT_UNIX
        inv.expires_at = expires_at
        inv.updated_at = now

    await session.flush()
    return relay_id


async def _require_desktop_uploader(
    session: AsyncSession,
    principal: TransferRoutePrincipal,
) -> Optional[str]:
    """Allow only admin principals or registered user devices (block overseas provider VPS tokens)."""
    if not isinstance(principal, NodePrincipal) or principal.is_admin or not principal.node_id:
        return None
    caller_node_id = str(principal.node_id)
    node = await NodeRepository(session).get_by_node_id(caller_node_id)
    if node is None or not _is_user_device(node, caller_node_id=None):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only registered desktop/NAS user devices may upload files",
        )
    return caller_node_id


async def _upsert_uploaded_manifest(
    session: AsyncSession,
    *,
    content_hash: str,
    file_name: str,
    size_bytes: int,
    chunk_size: int,
    creator_node_id: str,
    allowed_node_ids: list[str],
    preserve_existing_name: bool = True,
    chunk_hashes_json: Optional[str] = None,
) -> FileManifestORM:
    manifest_repo = FileManifestRepository(session)
    existing = await manifest_repo.get_by_content_hash(content_hash)
    principals: set[str] = {f"node:{nid}" for nid in allowed_node_ids if nid}
    if existing is not None:
        try:
            current_allowed = parse_allowed_file_principals(existing.allowed_principals_json or "[]")
            principals.update(current_allowed)
        except FileAccessPolicyError:
            pass
        if existing.owner_principal:
            principals.add(existing.owner_principal)
        if not (preserve_existing_name and existing.file_name):
            existing.file_name = file_name or existing.file_name
        existing.size_bytes = size_bytes
        existing.chunk_size = existing.chunk_size or chunk_size
        if not existing.chunk_hashes_json and chunk_hashes_json:
            existing.chunk_size = chunk_size
            existing.chunk_hashes_json = chunk_hashes_json
        existing.allowed_principals_json = json.dumps(sorted(principals))
        existing.updated_at = datetime.utcnow()
        await session.flush()
        return existing

    owner = f"node:{creator_node_id}" if creator_node_id else "node:system"
    principals.add(owner)
    manifest = FileManifestORM(
        content_hash=content_hash,
        size_bytes=size_bytes,
        file_name=file_name,
        chunk_size=chunk_size,
        chunk_hashes_json=chunk_hashes_json,
        created_by=creator_node_id or "system",
        owner_principal=owner,
        trust_domain="default",
        allowed_principals_json=json.dumps(sorted(principals)),
        required_posture_json="{}",
    )
    session.add(manifest)
    await session.flush()
    return manifest


async def _resolve_upload_target_node(
    session: AsyncSession,
    *,
    requested_target_id: Optional[str],
    caller_node_id: Optional[str],
) -> Optional[str]:
    nodes = await _fetch_all_nodes(session, limit=500)
    devices = _serialize_devices(nodes, caller_node_id=caller_node_id, now=datetime.utcnow())
    if requested_target_id:
        wanted = requested_target_id.strip()
        if any(d.node_id == wanted for d in devices):
            return wanted
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Registered target device {wanted} not found",
        )
    default_dev = next((d for d in devices if d.is_default_target), None)
    return default_dev.node_id if default_dev else None


def _build_provider_ssl_context(base_url: str) -> Optional[ssl.SSLContext]:
    if not base_url.lower().startswith("https://"):
        return None
    if is_reverse_relay_endpoint(base_url, settings.data_plane.reverse_relay_origin):
        return ssl.create_default_context()
    ca_file = str(getattr(settings.transfer, "provider_ca_file", "") or "").strip()
    if ca_file and os.path.isfile(ca_file):
        return ssl.create_default_context(cafile=ca_file)
    return ssl.create_default_context()


class _RejectProviderRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _provider_http_json(
    method: str,
    url: str,
    *,
    token: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    headers = {"Accept": "application/json"}
    body_bytes: Optional[bytes] = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    handlers: list[Any] = [urllib.request.ProxyHandler({}), _RejectProviderRedirects()]
    ctx = _build_provider_ssl_context(url)
    if ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
            return int(resp.status), parsed if isinstance(parsed, dict) else {}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
            parsed = json.loads(raw.decode("utf-8")) if raw else {"error": str(exc)}
        except Exception:
            parsed = {"error": str(exc)}
        return int(exc.code), parsed if isinstance(parsed, dict) else {"error": str(exc)}


def _probe_provider_upload_capable(base_url: str, *, timeout: float = 1.5) -> bool:
    try:
        status_code, data = _provider_http_json(
            "GET",
            f"{base_url.rstrip('/')}/agent/health",
            timeout=timeout,
        )
        if has_reverse_relay_path(base_url):
            routed_id = urlsplit(base_url).path.removeprefix("/r/")
            if data.get("node_id") != routed_id:
                return False
        return status_code == 200 and bool(data.get("upload_capable"))
    except Exception:
        return False


_UPLOAD_OPT_IN_TAGS = frozenset({"upload_provider", "external_upload_provider"})
_CN_EGRESS_TAG = "allow_cn_egress"


def _is_upload_provider_candidate(node: NodeORM) -> bool:
    relay_id = _relay_node_id()
    role = str(node.role or "").strip().lower()
    roles = _csv_tokens(node.roles)
    tags = _csv_tokens(node.tags)
    if node.node_id == relay_id or role == "internal_relay" or "internal_relay" in roles:
        return False
    if role != "provider" and "provider" not in roles:
        return False
    raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
    if raw_status != NodeStatus.ACTIVE.value:
        return False
    if node_egress_rejection(node) is not None:
        return False
    explicit_opt_in = bool(tags & _UPLOAD_OPT_IN_TAGS)
    if "reverse_relay" in tags and not explicit_opt_in:
        return False
    if _is_user_device(node):
        allow_user = bool(getattr(settings.transfer, "desktop_upload_allow_user_device_providers", False))
        if not (allow_user or explicit_opt_in):
            return False
    region = str(node.region or "").strip().upper()
    if region == "CN" or region.startswith("CN-"):
        allow_cn = bool(getattr(settings.transfer, "desktop_upload_allow_cn_providers", False))
        if not (allow_cn or (_CN_EGRESS_TAG in tags and explicit_opt_in)):
            return False
    return True


def _is_overseas_upload_provider_candidate(node: NodeORM) -> bool:
    return _is_upload_provider_candidate(node)


def _resolve_provider_base_url(
    node: NodeORM,
    latest_endpoint_hint: Optional[str] = None,
) -> Optional[str]:
    allow_loopback_http = settings.environment in {"local", "test"}
    if latest_endpoint_hint:
        hint = str(latest_endpoint_hint).strip()
        if is_authorized_provider_endpoint_for_node(
            hint,
            node_ip=node.ip_address,
            allow_loopback_http=allow_loopback_http,
        ):
            parts = urlsplit(hint)
            raw_path = parts.path or ""
            if "/agent/" in raw_path:
                prefix = raw_path.split("/agent/", 1)[0].rstrip("/")
            elif raw_path.rstrip("/") == "/agent":
                prefix = ""
            else:
                prefix = raw_path.rstrip("/")
            return f"{parts.scheme}://{parts.netloc}{prefix}"
    ip = str(node.ip_address or "").strip()
    if not ip:
        return None
    port = int(getattr(settings.transfer, "desktop_upload_provider_tls_port", 18444))
    host_authority = f"[{ip}]" if ":" in ip and not ip.startswith("[") else ip
    candidate = f"https://{host_authority}:{port}"
    if not is_authorized_provider_endpoint_for_node(
        candidate,
        node_ip=ip,
        allow_loopback_http=allow_loopback_http,
    ):
        return None
    return candidate


def _resolve_routable_provider_base_url(
    node: NodeORM, latest_endpoint_hint: Optional[str]
) -> Optional[str]:
    if "reverse_relay" in _csv_tokens(node.tags):
        try:
            return reverse_relay_base(settings.data_plane.reverse_relay_origin, node.node_id)
        except ValueError:
            return None
    if latest_endpoint_hint and has_reverse_relay_path(latest_endpoint_hint):
        return None
    return _resolve_provider_base_url(node, latest_endpoint_hint)


async def _select_multi_node_upload_providers(
    session: AsyncSession,
    *,
    desired_count: int,
    size_bytes: int,
) -> list[dict[str, Any]]:
    """Select healthy, storage-authorized, upload-capable overseas Providers."""
    if desired_count < 2:
        return []
    now = datetime.utcnow()
    stale_after = int(settings.data_plane.stale_after_seconds)
    fresh_cutoff = now - timedelta(seconds=stale_after)

    nodes = [node for node in await _fetch_all_nodes(session, limit=500)
             if _is_overseas_upload_provider_candidate(node)]
    authorized_ids = await DataPlaneStatusRepository(session).authorized_provider_ids(node.node_id for node in nodes)
    if len(authorized_ids) < desired_count:
        return []

    dp_stmt = select(NodeDataPlaneStatusORM).where(
        NodeDataPlaneStatusORM.node_id.in_(authorized_ids),
        NodeDataPlaneStatusORM.reported_up.is_(True),
        NodeDataPlaneStatusORM.provider_status == "healthy",
        NodeDataPlaneStatusORM.provider_verified_up.is_(True),
        NodeDataPlaneStatusORM.stale_at.is_(None),
    )
    dp_by_node = {
        row.node_id: row
        for row in (await session.execute(dp_stmt)).scalars().all()
        if row.server_received_at is not None and row.server_received_at >= fresh_cutoff
    }
    if len(dp_by_node) < desired_count:
        return []

    inv_stmt = (
        select(ProviderInventoryORM.provider_id, ProviderInventoryORM.endpoint_hint)
        .where(
            ProviderInventoryORM.provider_id.in_(list(dp_by_node.keys())),
            ProviderInventoryORM.endpoint_hint.is_not(None),
        )
        .order_by(ProviderInventoryORM.updated_at.desc())
    )
    endpoint_hint_by_node: dict[str, str] = {}
    for pid, hint in (await session.execute(inv_stmt)).all():
        if pid not in endpoint_hint_by_node and hint:
            endpoint_hint_by_node[pid] = str(hint)

    cred_mgr = NodeCredentialManager()
    required_gb = (2 * size_bytes / (1024.0**3)) + 2.0
    candidates: list[dict[str, Any]] = []
    for node in nodes:
        if node.node_id not in dp_by_node:
            continue
        policy = parse_node_tier_policy(node)
        if is_premium_node(node, policy) or policy.quota_exhausted:
            continue
        disk_free_gb: Optional[float] = None
        if node.disk_total_gb is not None and node.disk_total_gb > 0:
            used_pct = max(0.0, min(100.0, float(node.disk_used_pct or 0.0)))
            disk_free_gb = float(node.disk_total_gb) * (1.0 - used_pct / 100.0)
        if disk_free_gb is not None and disk_free_gb < required_gb:
            continue
        base_url = _resolve_routable_provider_base_url(node, endpoint_hint_by_node.get(node.node_id))
        if not base_url:
            continue
        try:
            token = cred_mgr.recover(node)
        except Exception:
            continue
        candidates.append(
            {
                "node_id": node.node_id,
                "base_url": base_url,
                "region": str(node.region or "").strip().upper(),
                "token": token,
                "disk_free_gb": disk_free_gb if disk_free_gb is not None else 100.0,
                "bandwidth_mbps": float(node.free_bandwidth_mbps) if node.free_bandwidth_mbps is not None else 100.0,
                "dp": dp_by_node[node.node_id],
            }
        )

    if len(candidates) < desired_count:
        return []

    candidates.sort(
        key=lambda item: (
            -item["disk_free_gb"],
            -item["bandwidth_mbps"],
            item["node_id"],
        )
    )
    probe_pool = candidates[: max(desired_count * 2, 6)]
    probe_results = await asyncio.gather(
        *(asyncio.to_thread(_probe_provider_upload_capable, item["base_url"]) for item in probe_pool)
    )
    ready = [item for item, ok in zip(probe_pool, probe_results) if ok]
    by_region: dict[str, list[dict[str, Any]]] = {}
    for item in ready:
        by_region.setdefault(item["region"], []).append(item)
    for region in by_region.values():
        if len(region) >= desired_count:
            return region[:desired_count]
    return ready[:desired_count] if len(ready) >= desired_count else []


async def _cleanup_remote_upload_sessions(
    session: AsyncSession,
    *,
    upload_id: str,
    targets: list[dict[str, Any]],
) -> None:
    if not targets:
        return
    cred_mgr = NodeCredentialManager()
    node_repo = NodeRepository(session)
    tasks = []
    for target in targets:
        provider_id = str(target.get("provider_id") or "").strip()
        base_url = str(target.get("base_url") or "").strip()
        if not provider_id or not base_url:
            continue
        node = await node_repo.get_by_node_id(provider_id)
        if node is None:
            continue
        try:
            node_token = cred_mgr.recover(node)
            tok = issue_upload_token(
                node_token,
                provider_id=provider_id,
                op="cleanup",
                upload_id=upload_id,
                ttl_seconds=120,
            )
        except Exception:
            continue
        url = f"{base_url.rstrip('/')}/agent/uploads/{quote(upload_id, safe='')}"
        tasks.append(asyncio.to_thread(_provider_http_json, "DELETE", url, token=tok, timeout=5.0))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def cleanup_multi_node_replicas(
    session: AsyncSession,
    *,
    content_hash: str,
    replica_providers: list[dict[str, str]],
) -> None:
    """Delete temporary uploaded replicas from overseas Providers after NAS delivery."""
    if not replica_providers:
        return
    cred_mgr = NodeCredentialManager()
    node_repo = NodeRepository(session)
    tasks = []
    for rep in replica_providers:
        provider_id = str(rep.get("provider_id") or "").strip()
        base_url = str(rep.get("base_url") or "").strip()
        if not provider_id or not base_url:
            continue
        node = await node_repo.get_by_node_id(provider_id)
        if node is None:
            continue
        try:
            node_token = cred_mgr.recover(node)
            tok = issue_upload_token(
                node_token,
                provider_id=provider_id,
                op="cleanup",
                content_hash=content_hash,
                ttl_seconds=120,
            )
        except Exception:
            continue
        url = f"{base_url.rstrip('/')}/agent/uploads/replicas/{quote(content_hash, safe='')}"
        tasks.append(asyncio.to_thread(_provider_http_json, "DELETE", url, token=tok, timeout=8.0))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _register_overseas_provider_replica(
    session: AsyncSession,
    *,
    provider_id: str,
    base_url: str,
    dp_row: NodeDataPlaneStatusORM,
    content_hash: str,
    ttl_seconds: int,
) -> None:
    now = datetime.utcnow()
    expires_at = now + timedelta(seconds=ttl_seconds)
    endpoint_url = f"{base_url.rstrip('/')}/agent/files/{quote(content_hash, safe='')}"
    inv_stmt = select(ProviderInventoryORM).where(
        ProviderInventoryORM.provider_id == provider_id,
        ProviderInventoryORM.content_hash == content_hash,
    )
    inv = (await session.execute(inv_stmt)).scalar_one_or_none()
    if inv is None:
        short_hash = content_hash.split(":", 1)[-1][:12]
        short_prov = re.sub(r"[^a-zA-Z0-9_-]", "", provider_id)[-12:] or "prov"
        inv = ProviderInventoryORM(
            inventory_id=f"inv_mn_{short_prov}_{short_hash}",
            provider_id=provider_id,
            content_hash=content_hash,
            protocols="http_range",
            endpoint_hint=endpoint_url,
            status="available",
            unavailable_reason=None,
            unavailable_at=None,
            declared_sequence=int(dp_row.sequence or 1),
            declared_release_sha256=dp_row.release_sha256,
            declared_process_id=dp_row.process_id,
            declared_process_started_at_unix=dp_row.process_started_at_unix,
            expires_at=expires_at,
        )
        session.add(inv)
    else:
        inv.endpoint_hint = endpoint_url
        inv.status = "available"
        inv.unavailable_reason = None
        inv.unavailable_at = None
        inv.declared_sequence = int(dp_row.sequence or 1)
        inv.declared_release_sha256 = dp_row.release_sha256
        inv.declared_process_id = dp_row.process_id
        inv.declared_process_started_at_unix = dp_row.process_started_at_unix
        inv.expires_at = expires_at
        inv.updated_at = now


@router.post(
    "/uploads/init",
    dependencies=[Depends(_require_desktop_v1_route)],
    response_model=DesktopUploadInitResponse,
    status_code=status.HTTP_201_CREATED,
)
async def init_desktop_upload(
    payload: DesktopUploadInitRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Initialize a parallel chunked desktop upload session (multi-node overseas direct by default)."""
    await asyncio.to_thread(desktop_upload_store.cleanup_expired)
    caller_node_id = await _require_desktop_uploader(session, principal)
    try:
        norm_hash = normalize_content_hash(payload.content_hash)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    target_node_id = await _resolve_upload_target_node(
        session,
        requested_target_id=payload.target_node_id,
        caller_node_id=caller_node_id,
    )

    # Check authorized instant deduplication: caller must already have access to the existing manifest
    manifest_repo = FileManifestRepository(session)
    existing_manifest = await manifest_repo.get_by_content_hash(norm_hash)
    caller_has_access = (
        existing_manifest is not None
        and int(existing_manifest.size_bytes) == int(payload.size_bytes)
        and (caller_node_id is None or _manifest_accessible_to_node(existing_manifest, caller_node_id))
    )
    has_live_replica = False
    if caller_has_access:
        inv_stmt = (
            select(ProviderInventoryORM.id)
            .where(
                ProviderInventoryORM.content_hash == norm_hash,
                ProviderInventoryORM.status == "available",
            )
            .limit(1)
        )
        has_live_replica = (await session.execute(inv_stmt)).scalar_one_or_none() is not None

    has_staged_blob = await asyncio.to_thread(
        desktop_upload_store.has_blob,
        norm_hash,
        payload.size_bytes,
    )
    instant = bool(caller_has_access and (has_live_replica or has_staged_blob))

    upload_id = f"upl_{secrets.token_hex(10)}"
    mode: Literal["multi_node", "single_relay"] = "single_relay"
    public_targets: list[DesktopUploadTargetSpec] = []
    internal_targets: list[dict[str, Any]] = []
    requested_chunk_size = payload.chunk_size

    multi_enabled = bool(getattr(settings.transfer, "desktop_upload_multi_node_enabled", True))
    multi_min_bytes = int(getattr(settings.transfer, "desktop_upload_multi_node_min_bytes", 1024 * 1024))
    multi_count = int(getattr(settings.transfer, "desktop_upload_multi_node_count", 3))

    if (
        not instant
        and payload.supports_multi_node
        and multi_enabled
        and payload.size_bytes >= multi_min_bytes
        and multi_count >= 2
    ):
        selected_providers = await _select_multi_node_upload_providers(
            session,
            desired_count=multi_count,
            size_bytes=payload.size_bytes,
        )
        if len(selected_providers) >= 2:
            mode = "multi_node"
            default_chunk = int(getattr(settings.transfer, "desktop_upload_chunk_bytes", 8 * 1024 * 1024))
            unit = 256 * 1024
            fair_chunk_size = max(unit, payload.size_bytes // len(selected_providers) // unit * unit)
            requested_chunk_size = min(requested_chunk_size or default_chunk, fair_chunk_size)
            effective_chunk = max(256 * 1024, min(int(requested_chunk_size), 64 * 1024 * 1024))
            total_chunks = max(1, math.ceil(payload.size_bytes / effective_chunk))
            token_ttl = min(
                86400,
                max(3600, int(getattr(settings.transfer, "desktop_upload_ttl_seconds", 24 * 3600))),
            )
            expires_iso = (datetime.utcnow() + timedelta(seconds=token_ttl)).isoformat() + "Z"
            buckets: list[list[int]] = [[] for _ in selected_providers]
            for idx in range(total_chunks):
                buckets[idx % len(selected_providers)].append(idx)
            for lane_idx, prov in enumerate(selected_providers):
                upload_tok = issue_upload_token(
                    prov["token"],
                    provider_id=prov["node_id"],
                    op="chunk_put",
                    upload_id=upload_id,
                    content_hash=norm_hash,
                    size_bytes=payload.size_bytes,
                    chunk_size=effective_chunk,
                    lane_index=lane_idx,
                    lane_count=len(selected_providers),
                    ttl_seconds=token_ttl,
                )
                internal_targets.append(
                    {
                        "lane_index": lane_idx,
                        "provider_id": prov["node_id"],
                        "base_url": prov["base_url"],
                        "chunk_indices": buckets[lane_idx],
                    }
                )
                public_targets.append(
                    DesktopUploadTargetSpec(
                        lane_index=lane_idx,
                        upload_url_template=f"{prov['base_url'].rstrip('/')}/agent/uploads/{upload_id}/chunks/{{chunk_index}}",
                        chunk_indices=buckets[lane_idx],
                        upload_token=upload_tok,
                        expires_at=expires_iso,
                    )
                )

    try:
        session_state = await asyncio.to_thread(
            desktop_upload_store.create_session,
            file_name=payload.file_name,
            size_bytes=payload.size_bytes,
            content_hash=norm_hash,
            chunk_size=requested_chunk_size,
            uploader_node_id=caller_node_id,
            target_node_id=target_node_id,
            auto_dispatch=payload.auto_dispatch,
            cleanup_after_delivery=payload.cleanup_after_delivery,
            skip_storage_reservation=instant or (mode == "multi_node"),
            mode=mode,
            multi_node_targets=internal_targets,
            upload_id=upload_id,
            target_folder=payload.target_folder,
        )
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    return DesktopUploadInitResponse(
        upload_id=session_state.upload_id,
        file_name=session_state.file_name,
        size_bytes=session_state.size_bytes,
        content_hash=session_state.content_hash,
        chunk_size=session_state.chunk_size,
        total_chunks=session_state.total_chunks,
        uploaded_chunks=list(range(session_state.total_chunks)) if instant else session_state.uploaded_chunks,
        target_node_id=session_state.target_node_id,
        instant=instant,
        status="ready_to_complete" if instant else "uploading",
        mode=mode,
        targets=public_targets,
    )


@router.put(
    "/uploads/{upload_id}/chunks/{chunk_index}",
    dependencies=[Depends(_require_desktop_v1_route)],
    response_model=DesktopUploadChunkResponse,
)
async def upload_desktop_chunk(
    upload_id: str,
    chunk_index: int,
    request: Request,
    x_chunk_sha256: Optional[str] = Header(default=None, alias="X-Chunk-SHA256"),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Upload one binary chunk at chunk_index (offloaded off event loop, safe for parallel streams)."""
    caller_node_id = await _require_desktop_uploader(session, principal)
    try:
        state = await asyncio.to_thread(desktop_upload_store.get_session, upload_id)
        if caller_node_id and state.uploader_node_id and state.uploader_node_id != caller_node_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Upload session belongs to another device")
        body = await request.body()
        res = await asyncio.to_thread(
            desktop_upload_store.write_chunk,
            upload_id,
            chunk_index,
            body,
            expected_chunk_sha256=x_chunk_sha256,
        )
        return DesktopUploadChunkResponse(**res)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post(
    "/uploads/{upload_id}/complete",
    dependencies=[Depends(_require_desktop_v1_route)],
    response_model=DesktopUploadCompleteResponse,
)
async def complete_desktop_upload(
    upload_id: str,
    request: Request,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
    transfer_service: TransferService = Depends(get_transfer_service),
):
    """Verify full SHA-256 off event loop, register manifest + relay replica, and auto-dispatch to NAS."""
    caller_node_id = await _require_desktop_uploader(session, principal)
    try:
        state = await asyncio.to_thread(desktop_upload_store.get_session, upload_id)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    if caller_node_id and state.uploader_node_id and state.uploader_node_id != caller_node_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Upload session belongs to another device")

    # Instant dedup fast-path: caller must already have access to existing manifest
    manifest_repo = FileManifestRepository(session)
    existing_manifest = await manifest_repo.get_by_content_hash(state.content_hash)
    caller_has_access = (
        existing_manifest is not None
        and int(existing_manifest.size_bytes) == int(state.size_bytes)
        and (caller_node_id is None or _manifest_accessible_to_node(existing_manifest, caller_node_id))
    )
    has_live_replica = False
    if caller_has_access:
        inv_stmt = (
            select(ProviderInventoryORM.id)
            .where(
                ProviderInventoryORM.content_hash == state.content_hash,
                ProviderInventoryORM.status == "available",
            )
            .limit(1)
        )
        has_live_replica = (await session.execute(inv_stmt)).scalar_one_or_none() is not None

    has_staged_blob = await asyncio.to_thread(
        desktop_upload_store.has_blob,
        state.content_hash,
        state.size_bytes,
    )
    instant = False
    ttl = int(getattr(settings.transfer, "desktop_upload_ttl_seconds", 24 * 3600))
    relay_id = _relay_node_id()
    extra_allowed_provider_ids: list[str] = []
    manifest_chunk_size = state.chunk_size
    manifest_chunk_hashes_json = None

    if state.mode == "multi_node" and state.multi_node_targets:
        cred_mgr = NodeCredentialManager()
        node_repo = NodeRepository(session)
        target_ids = [str(t.get("provider_id") or "").strip() for t in state.multi_node_targets if t.get("provider_id")]
        dp_stmt = select(NodeDataPlaneStatusORM).where(NodeDataPlaneStatusORM.node_id.in_(target_ids))
        dp_by_node = {row.node_id: row for row in (await session.execute(dp_stmt)).scalars().all()}

        prepared_targets: list[dict[str, Any]] = []
        chunk_sources: dict[str, dict[str, str]] = {}
        for t in state.multi_node_targets:
            pid = str(t.get("provider_id") or "").strip()
            base_url = str(t.get("base_url") or "").strip().rstrip("/")
            indices = [int(i) for i in (t.get("chunk_indices") or [])]
            node = await node_repo.get_by_node_id(pid)
            dp_row = dp_by_node.get(pid)
            if node is None or dp_row is None or not base_url:
                continue
            try:
                node_token = cred_mgr.recover(node)
                assemble_token = issue_upload_token(
                    node_token,
                    provider_id=pid,
                    op="assemble",
                    upload_id=upload_id,
                    content_hash=state.content_hash,
                    size_bytes=state.size_bytes,
                    ttl_seconds=600,
                )
                peer_get_token = issue_upload_token(
                    node_token,
                    provider_id=pid,
                    op="chunk_get",
                    upload_id=upload_id,
                    content_hash=state.content_hash,
                    ttl_seconds=600,
                )
            except Exception:
                continue
            for idx in indices:
                chunk_sources[str(idx)] = {
                    "url": f"{base_url}/agent/uploads/{quote(upload_id, safe='')}/chunks/{idx}",
                    "token": peer_get_token,
                }
            prepared_targets.append(
                {
                    "provider_id": pid,
                    "base_url": base_url,
                    "dp_row": dp_row,
                    "assemble_token": assemble_token,
                }
            )

        if not prepared_targets:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Multi-node upload targets are no longer available for assembly",
            )

        assemble_payload = {
            "content_hash": state.content_hash,
            "file_name": state.file_name,
            "size_bytes": state.size_bytes,
            "chunk_size": state.chunk_size,
            "total_chunks": state.total_chunks,
            "chunk_sources": chunk_sources,
        }
        assemble_timeout = max(60.0, min(600.0, state.size_bytes / (2 * 1024 * 1024) + 30.0))

        async def _call_assemble(item: dict[str, Any]) -> tuple[dict[str, Any], int, dict[str, Any]]:
            url = f"{item['base_url']}/agent/uploads/{quote(upload_id, safe='')}/assemble"
            try:
                code, data = await asyncio.to_thread(
                    _provider_http_json,
                    "POST",
                    url,
                    token=item["assemble_token"],
                    payload=assemble_payload,
                    timeout=assemble_timeout,
                )
                return item, code, data
            except Exception as exc:
                return item, 502, {"error": str(exc)}

        assemble_results = await asyncio.gather(*(_call_assemble(item) for item in prepared_targets))
        assembled_providers: list[dict[str, Any]] = []
        error_codes: list[int] = []
        error_msgs: list[str] = []
        for item, code, data in assemble_results:
            if (code == 200 and data.get("status") == "assembled"
                and data.get("content_hash") == state.content_hash and data.get("size_bytes") == state.size_bytes):
                assembled_providers.append(item)
                receipt_size = data.get("chunk_size")
                receipt_hashes = data.get("chunk_hashes")
                if isinstance(receipt_size, int) and receipt_size > 0 and isinstance(receipt_hashes, list) and receipt_hashes:
                    manifest_chunk_size = receipt_size
                    manifest_chunk_hashes_json = json.dumps(receipt_hashes, separators=(",", ":"))
            else:
                error_codes.append(code)
                error_msgs.append(f"{item['provider_id']}: HTTP {code} {data.get('error') or ''}".strip())

        # Clean up temporary chunk upload folders on all overseas targets right after assembly
        if assembled_providers:
            await _cleanup_remote_upload_sessions(
                session,
                upload_id=upload_id,
                targets=state.multi_node_targets,
            )

        if not assembled_providers:
            if 422 in error_codes:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="; ".join(error_msgs))
            if 409 in error_codes:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="; ".join(error_msgs))
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="; ".join(error_msgs))

        replica_meta_list: list[dict[str, str]] = []
        for item in assembled_providers:
            await _register_overseas_provider_replica(
                session,
                provider_id=item["provider_id"],
                base_url=item["base_url"],
                dp_row=item["dp_row"],
                content_hash=state.content_hash,
                ttl_seconds=ttl,
            )
            extra_allowed_provider_ids.append(item["provider_id"])
            replica_meta_list.append(
                {
                    "provider_id": item["provider_id"],
                    "base_url": item["base_url"],
                }
            )

        await asyncio.to_thread(
            desktop_upload_store.record_multi_node_replicas,
            content_hash=state.content_hash,
            file_name=state.file_name,
            size_bytes=state.size_bytes,
            uploader_node_id=state.uploader_node_id,
            target_node_id=state.target_node_id,
            cleanup_after_delivery=state.cleanup_after_delivery,
            replica_providers=replica_meta_list,
        )
        await asyncio.to_thread(desktop_upload_store.abort_session, upload_id)
        has_staged_blob = False
    elif len(state.uploaded_chunks) < state.total_chunks and caller_has_access and (has_live_replica or has_staged_blob):
        instant = True
        await asyncio.to_thread(desktop_upload_store.abort_session, upload_id)
    else:
        try:
            state, _ = await asyncio.to_thread(desktop_upload_store.finalize_session, upload_id)
            has_staged_blob = True
            if state.manifest_chunk_size and state.chunk_hashes:
                manifest_chunk_size = state.manifest_chunk_size
                manifest_chunk_hashes_json = json.dumps(state.chunk_hashes, separators=(",", ":"))
        except DesktopUploadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    if has_staged_blob:
        public_base = _resolve_public_base_url(request)
        relay_id = await _ensure_upload_relay_provider(
            session,
            public_base_url=public_base,
            content_hash=state.content_hash,
            ttl_seconds=ttl,
        )

    allowed_ids = [
        nid
        for nid in (caller_node_id, state.target_node_id, relay_id if has_staged_blob else None, *extra_allowed_provider_ids)
        if nid
    ]
    manifest = await _upsert_uploaded_manifest(
        session,
        content_hash=state.content_hash,
        file_name=state.file_name,
        size_bytes=state.size_bytes,
        chunk_size=manifest_chunk_size,
        creator_node_id=caller_node_id or "system",
        allowed_node_ids=allowed_ids,
        preserve_existing_name=True,
        chunk_hashes_json=manifest_chunk_hashes_json,
    )

    dispatch_res: Optional[DesktopDispatchResponse] = None
    if state.auto_dispatch and state.target_node_id:
        ttl_seconds = _auto_ttl_seconds(int(manifest.size_bytes))
        expires_at = datetime.utcnow() + timedelta(seconds=ttl_seconds)
        try:
            created = await transfer_service.create_request(
                TransferRequestCreate(
                    consumer_id=state.target_node_id,
                    content_hash=manifest.content_hash,
                    requested_offset=0,
                    requested_length=int(manifest.size_bytes),
                    target_folder=state.target_folder,
                    expires_at=expires_at,
                ),
                auto_plan=True,
            )
            transfer_event_bus.notify("request_created", created.request_id)
            plan_id: Optional[str] = None
            try:
                plans = await transfer_service.list_plans_for_request(created.request_id, limit=1)
                if plans:
                    plan_id = plans[0].plan_id
            except Exception:
                plan_id = None
            if not plan_id:
                raise RuntimeError("No active download plan was created for target device")
            dispatch_res = DesktopDispatchResponse(
                request_id=created.request_id,
                plan_id=plan_id,
                target_node_id=state.target_node_id,
                content_hash=manifest.content_hash,
                file_name=manifest.file_name or manifest.content_hash,
                size_bytes=int(manifest.size_bytes),
                status=created.status,
            )
        except Exception as exc:
            # Never swallow dispatch failure and report fake success to the user!
            await session.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"文件已校验入库，但自动下发至目标设备 {state.target_node_id} 失败: {exc}",
            ) from None

    await session.commit()
    return DesktopUploadCompleteResponse(
        upload_id=upload_id,
        content_hash=manifest.content_hash,
        file_name=manifest.file_name or state.file_name,
        size_bytes=int(manifest.size_bytes),
        status="completed",
        instant=instant,
        dispatch=dispatch_res,
    )


@router.delete("/uploads/{upload_id}", dependencies=[Depends(_require_desktop_v1_route)])
async def abort_desktop_upload(
    upload_id: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Abort an in-progress upload session and reclaim staging disk space."""
    caller_node_id = await _require_desktop_uploader(session, principal)
    try:
        state = await asyncio.to_thread(desktop_upload_store.get_session, upload_id)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    if caller_node_id and state.uploader_node_id and state.uploader_node_id != caller_node_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Upload session belongs to another device")
    if state.mode == "multi_node" and state.multi_node_targets:
        await _cleanup_remote_upload_sessions(
            session,
            upload_id=upload_id,
            targets=state.multi_node_targets,
        )
    await asyncio.to_thread(desktop_upload_store.abort_session, upload_id)
    return {"ok": True, "upload_id": upload_id}


@router.post("/uploads/cleanup", dependencies=[Depends(_require_desktop_v1_route)])
async def cleanup_desktop_uploads(
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Clean up expired upload sessions and relay blobs, and expire stale relay inventory."""
    _ = principal
    report = await asyncio.to_thread(desktop_upload_store.cleanup_expired)
    cleaned_blobs: list[str] = report["cleaned_blobs"]
    if cleaned_blobs:
        relay_id = _relay_node_id()
        stmt = select(ProviderInventoryORM).where(
            ProviderInventoryORM.provider_id == relay_id,
            ProviderInventoryORM.content_hash.in_(cleaned_blobs),
        )
        rows = list((await session.execute(stmt)).scalars().all())
        now = datetime.utcnow()
        for row in rows:
            row.status = "unavailable"
            row.unavailable_reason = "expired_cleanup"
            row.unavailable_at = now
        await session.commit()
    return report


def _parse_single_byte_range(range_header: Optional[str], size_bytes: int) -> tuple[int, int, bool]:
    if not range_header:
        return 0, max(0, size_bytes - 1), False
    raw = range_header.strip()
    if not raw.lower().startswith("bytes=") or "," in raw:
        raise HTTPException(status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE, detail="Invalid Range header")
    spec = raw[6:].strip()
    start_s, sep, end_s = spec.partition("-")
    if not sep:
        raise HTTPException(status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE, detail="Invalid Range header")
    try:
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0:
                raise ValueError
            start = max(0, size_bytes - suffix)
            end = size_bytes - 1
        else:
            start = int(start_s)
            end = size_bytes - 1 if end_s == "" else min(int(end_s), size_bytes - 1)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE, detail="Invalid Range bounds") from None
    if start < 0 or end < start or start >= size_bytes:
        raise HTTPException(status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE, detail="Range out of bounds")
    return start, end, True


def _authorize_blob_request(
    *,
    content_hash: str,
    authorization: Optional[str],
    plan_id: Optional[str],
    consumer_id: Optional[str],
    start: int,
    end: int,
    partial: bool,
    size_bytes: int,
) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Bearer transfer token")
    token = authorization[7:].strip()
    if not token or not plan_id or not consumer_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing transfer scope headers")
    relay_id = _relay_node_id()
    relay_token = NodeCredentialManager().derive(relay_id, 1).token
    try:
        claims = verify_transfer_token(
            token,
            relay_token,
            provider_id=relay_id,
            consumer_id=consumer_id.strip(),
            content_hash=content_hash,
            plan_id=plan_id.strip(),
            overlay_provider="direct_https",
            provider_peer_id=relay_id,
            consumer_peer_id=consumer_id.strip(),
        )
    except (TransferTokenError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Transfer token rejected: {exc}") from None

    grant_start = int(claims.get("range_start", 0))
    grant_len = int(claims.get("range_length", 0))
    req_start = start if partial else 0
    req_end = end if partial else size_bytes - 1
    if grant_len <= 0 or req_start < grant_start or (req_end + 1) > (grant_start + grant_len):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requested range exceeds transfer grant")
    return claims


class ExternalStoragePoolItem(BaseModel):
    pool_id: str
    name: str
    member_count: int


class ExternalProviderReadinessItem(BaseModel):
    node_id: str
    name: str
    region: str
    ip_address: str
    tier: int
    tags: list[str]
    transport_mode: Literal["direct_https", "reverse_relay"] = "direct_https"
    heartbeat_online: bool
    storage_pool_authorized: bool
    pool_ids: list[str]
    data_plane_healthy: bool
    data_plane_stale: bool
    provider_status: str
    provider_verified_up: bool
    upload_candidate: bool
    ready_for_download: bool
    has_https_endpoint: bool = False
    endpoint_base: Optional[str] = None
    last_seen_at: str
    blocking_reasons: list[str]


class ExternalNodesReadinessSummary(BaseModel):
    total_providers: int
    ready_providers: int
    upload_ready_providers: int
    unverified_providers: int
    unauthorized_providers: int
    reverse_relay_providers: int = 0


class ExternalNodesReadinessResponse(BaseModel):
    direct_https_enabled: bool
    default_tls_port: int
    reverse_relay_origin: str = ""
    allow_cn_upload_providers: bool
    allow_user_device_upload_providers: bool
    storage_pools: list[ExternalStoragePoolItem]
    summary: ExternalNodesReadinessSummary
    nodes: list[ExternalProviderReadinessItem]


def _is_external_provider_node(node: NodeORM) -> bool:
    relay_id = _relay_node_id()
    role = str(node.role or "").strip().lower()
    roles = _csv_tokens(node.roles)
    if node.node_id == relay_id or role == "internal_relay" or "internal_relay" in roles:
        return False
    return role == "provider" or "provider" in roles


@router.get("/external-nodes/readiness", response_model=ExternalNodesReadinessResponse)
async def get_external_nodes_readiness(
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Return 4-gate transport readiness diagnostics for external Provider nodes.

    Access & redaction boundary:
    - Admins receive full diagnostics including node IPs and endpoint URLs.
    - Registered end-user devices (desktop / NAS) receive readiness status with
      backend VPS IPs and endpoint URLs redacted.
    - External VPS / provider-only nodes are rejected with HTTP 403 so a
      compromised provider cannot enumerate the fleet.
    """
    is_admin = not isinstance(principal, NodePrincipal) or bool(getattr(principal, "is_admin", False))
    if not is_admin:
        caller_id = str(getattr(principal, "node_id", "") or "").strip()
        caller_node = await NodeRepository(session).get_by_node_id(caller_id) if caller_id else None
        caller_status = (
            caller_node.status.value
            if caller_node is not None and hasattr(caller_node.status, "value")
            else str(getattr(caller_node, "status", ""))
        )
        if (
            caller_node is None
            or caller_status in {NodeStatus.DRAFT.value, NodeStatus.DISABLED.value}
            or not _is_user_device(caller_node)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators or registered user devices may inspect transport readiness",
            )

    now = datetime.utcnow()
    stale_after = int(getattr(settings.data_plane, "stale_after_seconds", 75))
    fresh_cutoff = now - timedelta(seconds=stale_after)

    all_nodes = await _fetch_all_nodes(session, limit=500)
    provider_nodes = [n for n in all_nodes if _is_external_provider_node(n)]
    provider_ids = [n.node_id for n in provider_nodes]

    # Enabled storage pools and memberships
    pool_rows = (
        await session.execute(
            select(ResourcePoolORM).where(
                ResourcePoolORM.pool_type == "storage",
                ResourcePoolORM.enabled.is_(True),
            )
        )
    ).scalars().all()
    pool_ids_set = {p.pool_id for p in pool_rows}

    member_rows = (
        await session.execute(
            select(ResourcePoolMemberORM.pool_id, ResourcePoolMemberORM.node_id).where(
                ResourcePoolMemberORM.pool_id.in_(pool_ids_set) if pool_ids_set else False,
                ResourcePoolMemberORM.enabled.is_(True),
                ResourcePoolMemberORM.allocation_ratio > 0,
            )
        )
    ).all() if pool_ids_set else []

    pools_by_node: dict[str, list[str]] = {}
    member_count_by_pool: dict[str, int] = {p.pool_id: 0 for p in pool_rows}
    for pid, nid in member_rows:
        pools_by_node.setdefault(nid, []).append(pid)
        if pid in member_count_by_pool:
            member_count_by_pool[pid] += 1

    storage_pools = [
        ExternalStoragePoolItem(
            pool_id=p.pool_id,
            name=p.name or p.pool_id,
            member_count=member_count_by_pool.get(p.pool_id, 0),
        )
        for p in sorted(pool_rows, key=lambda item: item.pool_id)
    ]

    dp_repo = DataPlaneStatusRepository(session)
    authorized_ids = await dp_repo.authorized_provider_ids(provider_ids)
    dp_by_node = await dp_repo.get_many(provider_ids)

    endpoint_hint_by_node: dict[str, str] = {}
    if provider_ids:
        inv_stmt = (
            select(ProviderInventoryORM.provider_id, ProviderInventoryORM.endpoint_hint)
            .where(
                ProviderInventoryORM.provider_id.in_(provider_ids),
                ProviderInventoryORM.endpoint_hint.is_not(None),
            )
            .order_by(ProviderInventoryORM.updated_at.desc())
        )
        for pid, hint in (await session.execute(inv_stmt)).all():
            if pid not in endpoint_hint_by_node and hint:
                endpoint_hint_by_node[pid] = str(hint)

    items: list[ExternalProviderReadinessItem] = []
    ready_count = 0
    upload_ready_count = 0
    unverified_count = 0
    unauthorized_count = 0
    reverse_relay_count = 0
    reverse_relay_origin = str(getattr(settings.data_plane, "reverse_relay_origin", "") or "").strip()

    for node in provider_nodes:
        online = _node_is_online(node, now)
        policy = parse_node_tier_policy(node)
        node_tags = _csv_tokens(node.tags)
        is_reverse = "reverse_relay" in node_tags
        transport_mode: Literal["direct_https", "reverse_relay"] = "reverse_relay" if is_reverse else "direct_https"
        if is_reverse:
            reverse_relay_count += 1
        pool_authorized = node.node_id in authorized_ids
        dp = dp_by_node.get(node.node_id)
        dp_stale = True
        dp_healthy = False
        dp_verified = False
        dp_status = "missing"
        if dp is not None:
            dp_status = str(dp.provider_status or "unknown")
            dp_stale = dp.stale_at is not None or dp.server_received_at is None or dp.server_received_at < fresh_cutoff
            dp_healthy = bool(dp.reported_up and dp_status == "healthy" and not dp_stale)
            dp_verified = bool(dp.provider_verified_up and dp_healthy)

        endpoint_base = _resolve_routable_provider_base_url(node, endpoint_hint_by_node.get(node.node_id))
        has_https_endpoint = bool(endpoint_base and urlsplit(endpoint_base).scheme == "https")

        reasons: list[str] = []
        raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
        if raw_status != NodeStatus.ACTIVE.value:
            reasons.append(f"节点状态为 {raw_status}（需要 active）")
        elif not online:
            reasons.append("控制面心跳超时离线")
        if not pool_authorized:
            egress_block = node_egress_rejection(node)
            if egress_block == "cn_egress_forbidden":
                reasons.append("CN 区域默认禁止对外供流（需管理员为节点添加 allow_cn_egress 标签）")
            elif egress_block:
                reasons.append(f"节点出口策略禁止供流（{egress_block}）")
            else:
                reasons.append("尚未加入启用中的 storage 资源池")
            unauthorized_count += 1
        if dp is None:
            if is_reverse:
                reasons.append("未收到数据面状态上报（OpenSSH 反向中继 Provider 尚未上线或健康探针未通）")
            else:
                reasons.append("未收到数据面状态上报（fognas-provider 未启动）")
        elif dp_stale:
            reasons.append("数据面心跳已过期（>75s）")
        elif not dp_healthy:
            reasons.append(f"数据面状态异常（{dp_status}）")
        if dp_healthy and not dp_verified:
            reasons.append("尚未完成目录验证（provider_verified_up=false）")
            unverified_count += 1
        if not has_https_endpoint:
            if is_reverse:
                if not reverse_relay_origin:
                    reasons.append("控制面未配置反向中继域名（CP_DATA_PLANE_REVERSE_RELAY_ORIGIN）")
                else:
                    reasons.append("节点 ID 或反向中继域名不符合规范，无法生成 /r/<node_id> 入口")
            else:
                reasons.append("缺少 HTTPS 传输入口（需要 18444 TLS 或中继入口）")

        ready_for_download = bool(
            raw_status == NodeStatus.ACTIVE.value
            and online
            and pool_authorized
            and dp_healthy
            and dp_verified
            and has_https_endpoint
        )
        upload_candidate = bool(
            ready_for_download
            and _is_upload_provider_candidate(node)
            and not is_premium_node(node, policy)
            and not policy.quota_exhausted
        )
        if ready_for_download:
            ready_count += 1
        if upload_candidate:
            upload_ready_count += 1

        items.append(
            ExternalProviderReadinessItem(
                node_id=node.node_id,
                name=node.name or node.node_id,
                region=str(node.region or "").strip().upper() or "--",
                ip_address=str(node.ip_address or "") if is_admin else "",
                tier=int(policy.tier),
                tags=sorted(node_tags) if is_admin else [],
                transport_mode=transport_mode,
                heartbeat_online=online,
                storage_pool_authorized=pool_authorized,
                pool_ids=sorted(set(pools_by_node.get(node.node_id, []))),
                data_plane_healthy=dp_healthy,
                data_plane_stale=dp_stale,
                provider_status=dp_status,
                provider_verified_up=dp_verified,
                upload_candidate=upload_candidate,
                ready_for_download=ready_for_download,
                has_https_endpoint=has_https_endpoint,
                endpoint_base=endpoint_base if is_admin else None,
                last_seen_at=_format_last_seen(node, online=online, is_current=False, now=now),
                blocking_reasons=reasons,
            )
        )

    items.sort(
        key=lambda item: (
            0 if item.ready_for_download else 1,
            0 if item.heartbeat_online else 1,
            item.node_id.lower(),
        )
    )

    return ExternalNodesReadinessResponse(
        direct_https_enabled=bool(getattr(settings.data_plane, "direct_https_enabled", False)),
        default_tls_port=int(getattr(settings.transfer, "desktop_upload_provider_tls_port", 18444)),
        reverse_relay_origin=reverse_relay_origin,
        allow_cn_upload_providers=bool(getattr(settings.transfer, "desktop_upload_allow_cn_providers", False)),
        allow_user_device_upload_providers=bool(getattr(settings.transfer, "desktop_upload_allow_user_device_providers", False)),
        storage_pools=storage_pools,
        summary=ExternalNodesReadinessSummary(
            total_providers=len(items),
            ready_providers=ready_count,
            upload_ready_providers=upload_ready_count,
            unverified_providers=unverified_count,
            unauthorized_providers=unauthorized_count,
            reverse_relay_providers=reverse_relay_count,
        ),
        nodes=items,
    )


RELAY_V2_PROBE_LIMIT = 64


def _desktop_upload_v1_enabled() -> bool:
    """The desktop v1 transfer path (provider staging upload, download-plan dispatch, blob relay)
    is retired in favour of relay-v2. CP_DESKTOP_UPLOAD_V1_ENABLED=1 re-opens it (rollback switch).
    """
    return os.getenv("CP_DESKTOP_UPLOAD_V1_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


async def _relay_v2_existing_landing(
    session: AsyncSession,
    *,
    content_hash: str,
    target_node_id: str,
    caller_node_id: Optional[str],
) -> Optional[FileLandingORM]:
    """Verified landing of this content on the target, if the caller may know about it."""
    landing = (
        await session.execute(
            select(FileLandingORM)
            .where(
                FileLandingORM.content_hash == content_hash,
                FileLandingORM.node_id == target_node_id,
            )
            .order_by(FileLandingORM.landed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if landing is None:
        return None
    if caller_node_id:
        manifest = await FileManifestRepository(session).get_by_content_hash(content_hash)
        if manifest is None or not _manifest_accessible_to_node(manifest, caller_node_id):
            return None
    return landing


def _probe_provider_relay_v2_capable(base_url: str, timeout: float = 3.0) -> bool:
    """Return True only when the overseas Provider explicitly advertises `relay_v2: true`."""
    cached = relay_v2_probe_cache.get(base_url)
    if cached is not None:
        return cached
    ok = _probe_provider_relay_v2_capable_uncached(base_url, timeout)
    relay_v2_probe_cache.put(base_url, ok)
    return ok


def _probe_provider_relay_v2_capable_uncached(base_url: str, timeout: float) -> bool:
    try:
        status_code, data = _provider_http_json(
            "GET",
            f"{base_url.rstrip('/')}/agent/health",
            timeout=timeout,
        )
        if has_reverse_relay_path(base_url):
            routed_id = urlsplit(base_url).path.removeprefix("/r/")
            if data.get("node_id") != routed_id:
                return False
        return status_code == 200 and bool(data.get("relay_v2"))
    except Exception:
        return False


async def _select_relay_v2_providers(
    session: AsyncSession,
    *,
    desired_count: int = 3,
    size_bytes: int = 0,
) -> list[dict[str, Any]]:
    """Select Top-K healthy overseas Providers that advertise `relay_v2: true` on `/agent/health`."""
    now = datetime.utcnow()
    stale_after = int(settings.data_plane.stale_after_seconds)
    fresh_cutoff = now - timedelta(seconds=stale_after)

    nodes = [
        node
        for node in await _fetch_all_nodes(session, limit=500)
        if _is_overseas_upload_provider_candidate(node)
    ]
    authorized_ids = await DataPlaneStatusRepository(session).authorized_provider_ids(
        node.node_id for node in nodes
    )
    if not authorized_ids:
        return []

    excluded_nodes = {
        tok.strip()
        for tok in os.getenv("CP_RELAY_V2_EXCLUDE_NODES", "").split(",")
        if tok.strip()
    }
    eligible_ids = [nid for nid in authorized_ids if nid not in excluded_nodes]
    if not eligible_ids:
        return []

    dp_stmt = select(NodeDataPlaneStatusORM).where(
        NodeDataPlaneStatusORM.node_id.in_(eligible_ids),
        NodeDataPlaneStatusORM.reported_up.is_(True),
        NodeDataPlaneStatusORM.provider_status == "healthy",
        NodeDataPlaneStatusORM.stale_at.is_(None),
    )
    dp_by_node = {
        row.node_id: row
        for row in (await session.execute(dp_stmt)).scalars().all()
        if row.server_received_at is not None and row.server_received_at >= fresh_cutoff
    }
    if not dp_by_node:
        return []

    inv_stmt = (
        select(ProviderInventoryORM)
        .where(
            ProviderInventoryORM.provider_id.in_(list(dp_by_node)),
            ProviderInventoryORM.endpoint_hint.is_not(None),
        )
        .order_by(ProviderInventoryORM.updated_at.desc(), ProviderInventoryORM.id.desc())
    )
    latest_hint: dict[str, str] = {}
    for inv in (await session.execute(inv_stmt)).scalars().all():
        if inv.provider_id not in latest_hint and inv.endpoint_hint:
            latest_hint[inv.provider_id] = str(inv.endpoint_hint)

    cred_mgr = NodeCredentialManager()
    candidates: list[dict[str, Any]] = []
    for node in nodes:
        if node.node_id not in dp_by_node:
            continue
        policy = parse_node_tier_policy(node)
        if is_premium_node(node, policy) or policy.quota_exhausted:
            continue
        base_url = _resolve_routable_provider_base_url(node, latest_hint.get(node.node_id))
        if not base_url:
            continue
        try:
            tok = cred_mgr.recover(node)
        except Exception:
            continue
        region_code = str(node.region or "").strip().upper() or "UNKNOWN"
        if region_code in {"HK", "JP", "SG", "KR", "TW"} or region_code.startswith(("HK-", "JP-", "SG-", "KR-", "TW-")):
            region_rank = 0
        elif region_code in {"US", "CA"} or region_code.startswith(("US-", "CA-")):
            region_rank = 1
        else:
            region_rank = 2
        raw_bw = float(
            getattr(node, "free_bandwidth_mbps", None)
            or getattr(node, "bandwidth_mbps", None)
            or getattr(node, "max_bandwidth_mbps", None)
            or 0.0
        )
        effective_bw = raw_bw if raw_bw > 0.0 else 500.0
        perf_score = relay_v2_store.provider_score(node.node_id, effective_bw, now=now)
        raw_rtt = getattr(node, "rtt_ms", None)
        rtt_bucket = int(float(raw_rtt) // 150.0) if isinstance(raw_rtt, (int, float)) and raw_rtt > 0 else 2
        candidates.append(
            {
                "node_id": node.node_id,
                "base_url": base_url,
                "token": tok,
                "region": region_code,
                "region_rank": region_rank,
                "rtt_bucket": rtt_bucket,
                "tier": int(policy.tier),
                "bw": effective_bw,
                "score": perf_score,
                "parallelism_cap": max(1, int(os.getenv("CP_RELAY_V2_PROVIDER_PARALLELISM", "4") or 4)),
            }
        )

    candidates.sort(key=lambda item: (item["tier"], item["region_rank"], item["rtt_bucket"], -item["score"], item["node_id"]))
    # relay_v2 support is only known by probing, and while the fleet is mixed (Python and Rust
    # providers) the capable nodes can rank anywhere, so probe every eligible candidate up to a
    # bound rather than only the top few by bandwidth (concurrent, 3 s timeout each).
    probe_pool = candidates[:RELAY_V2_PROBE_LIMIT]
    if not probe_pool:
        return []
    probe_results = await asyncio.gather(
        *(asyncio.to_thread(_probe_provider_relay_v2_capable, item["base_url"]) for item in probe_pool)
    )
    ready = [item for item, ok in zip(probe_pool, probe_results) if ok]
    return ready[: max(1, desired_count)]


class RelayV2ProviderStat(BaseModel):
    mbps: float = Field(default=0.0, ge=0.0)
    chunks_ok: int = Field(default=0, ge=0)
    chunks_failed: int = Field(default=0, ge=0)


class RelayV2ReadyChunk(BaseModel):
    chunk_index: int = Field(..., ge=0)
    provider_id: str = Field(..., min_length=1, max_length=64)


class RelayV2ChunksReadyRequest(BaseModel):
    chunks: list[RelayV2ReadyChunk] = Field(default_factory=list, max_length=1024)
    uploader_done: bool = Field(default=False)
    provider_stats: dict[str, RelayV2ProviderStat] = Field(default_factory=dict)


class RelayV2InitRequest(BaseModel):
    file_name: str = Field(..., min_length=1, max_length=255)
    size_bytes: int = Field(..., ge=1, le=500 * 1024**3)
    content_hash: str = Field(..., min_length=64, max_length=128)
    blake3_hash: Optional[str] = Field(default=None, max_length=128)
    chunk_size: Optional[int] = Field(default=None, ge=256 * 1024, le=16 * 1024 * 1024)
    target_node_id: Optional[str] = Field(default=None, max_length=64)
    target_folder: Optional[str] = Field(default=None, max_length=255)
    is_micro_bundle: bool = Field(default=False)
    tail_mirror_ratio: float = Field(default=0.10, ge=0.0, le=0.25)
    max_providers: int = Field(default=8, ge=1, le=64)
    dynamic_routing: bool = Field(default=False)
    # The client can wait on another live session for the same content instead of uploading
    # it again (answer: `in_flight: true` + that session's transfer_id). Older clients omit it.
    dedup_in_flight: bool = Field(default=False)

    @field_validator("target_folder", mode="before")
    @classmethod
    def _validate_r2_target_folder(cls, value: Any) -> Optional[str]:
        if value is None or value == "":
            return None
        try:
            return normalize_target_folder(value)
        except TargetFolderError as exc:
            raise ValueError(str(exc)) from None


class RelayV2UnpackedEntry(BaseModel):
    """One file of a micro-bundle as the consumer verified and placed it."""

    rel_path: str = Field(..., min_length=1, max_length=1024)
    landed_path: str = Field(..., min_length=1, max_length=1024)
    size_bytes: int = Field(..., ge=0)
    content_hash: str = Field(..., min_length=64, max_length=128)


class RelayV2CompleteRequest(BaseModel):
    success: bool = True
    landed_path: Optional[str] = Field(default=None, max_length=1024)
    unpacked_files: list[str] = Field(default_factory=list, max_length=100_000)
    unpacked_entries: list[RelayV2UnpackedEntry] = Field(default_factory=list, max_length=100_000)
    bytes_transferred: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    avg_mbps: float = Field(default=0.0, ge=0.0)
    error: Optional[str] = Field(default=None, max_length=2048)
    provider_stats: dict[str, RelayV2ProviderStat] = Field(default_factory=dict)


async def _open_relay_v2_session(
    session: AsyncSession,
    *,
    file_name: str,
    size_bytes: int,
    content_hash: str,
    blake3_hash: Optional[str],
    chunk_size: Optional[int],
    uploader_node_id: Optional[str],
    target_node_id: str,
    target_folder: Optional[str],
    is_micro_bundle: bool,
    tail_mirror_ratio: float,
    max_providers: int,
    fetch_id: Optional[str] = None,
    dynamic_routing: bool = False,
):
    """Pick relay providers, mint per-capability tokens and register a live relay-v2 session."""
    selected = await _select_relay_v2_providers(
        session,
        desired_count=max_providers,
        size_bytes=size_bytes,
    )
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="no_relay_v2_providers",
        )

    transfer_id = f"r2_{secrets.token_hex(10)}"
    ttl_seconds = relay_v2_ttl_seconds(size_bytes)
    expires_iso = (datetime.utcnow() + timedelta(seconds=ttl_seconds)).isoformat() + "Z"
    bindings: list[RelayV2ProviderBinding] = []
    for prov in selected:
        put_tok = issue_upload_token(
            prov["token"],
            provider_id=prov["node_id"],
            op="relay_put",
            upload_id=transfer_id,
            content_hash=content_hash,
            ttl_seconds=ttl_seconds,
        )
        get_tok = issue_upload_token(
            prov["token"],
            provider_id=prov["node_id"],
            op="relay_get",
            upload_id=transfer_id,
            content_hash=content_hash,
            ttl_seconds=ttl_seconds,
        )
        ack_tok = issue_upload_token(
            prov["token"],
            provider_id=prov["node_id"],
            op="relay_ack",
            upload_id=transfer_id,
            content_hash=content_hash,
            ttl_seconds=ttl_seconds,
        )
        bindings.append(
            RelayV2ProviderBinding(
                provider_id=prov["node_id"],
                base_url=prov["base_url"],
                parallelism_cap=int(prov.get("parallelism_cap", 4)),
                relay_put_token=put_tok,
                relay_get_token=get_tok,
                relay_ack_token=ack_tok,
                expires_at=expires_iso,
            )
        )

    measured = {
        b.provider_id: w
        for b in bindings
        if (w := relay_v2_store.provider_weight(b.provider_id)) is not None
    }
    provider_weights: Optional[dict[str, float]] = None
    if measured:
        avg_w = sum(measured.values()) / len(measured)
        provider_weights = {b.provider_id: measured.get(b.provider_id, avg_w) for b in bindings}

    return relay_v2_store.create_session(
        file_name=file_name,
        size_bytes=size_bytes,
        content_hash=content_hash,
        blake3_hash=blake3_hash,
        requested_chunk_size=chunk_size,
        uploader_node_id=uploader_node_id,
        target_node_id=target_node_id,
        target_folder=target_folder,
        is_micro_bundle=is_micro_bundle,
        providers=bindings,
        tail_mirror_ratio=tail_mirror_ratio,
        ttl_seconds=ttl_seconds,
        transfer_id=transfer_id,
        fetch_id=fetch_id,
        dynamic_routing=dynamic_routing,
        provider_weights=provider_weights,
    )


@router.post("/relay-v2/init", status_code=status.HTTP_201_CREATED)
async def init_relay_v2_session(
    payload: RelayV2InitRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Open a zero-assemble v2 Cut-Through Micro-Chunk Relay pipeline between Desktop and NAS."""
    caller_node_id = await _require_desktop_uploader(session, principal)
    try:
        norm_hash = normalize_content_hash(payload.content_hash)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    target_node_id = await _resolve_upload_target_node(
        session,
        requested_target_id=payload.target_node_id,
        caller_node_id=caller_node_id,
    )
    if not target_node_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="no_upload_target")
    # Duplicates of one file (e.g. "IMG (1).jpg" copies in a batch) arrive concurrently; holding
    # the per-(content, target) lock across the landing check, the live-session check and the
    # session creation makes the later ones see the first instead of sending the bytes twice.
    async with relay_v2_init_locks.hold((norm_hash, target_node_id)):
        landed = await _relay_v2_existing_landing(
            session,
            content_hash=norm_hash,
            target_node_id=target_node_id,
            caller_node_id=caller_node_id,
        )
        if landed is not None:
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={
                    "already_landed": True,
                    "mode": "relay_v2",
                    "status": "landed",
                    "content_hash": norm_hash,
                    "target_node_id": target_node_id,
                    "landed_path": landed.stored_path,
                    "landed_at": landed.landed_at.isoformat() + "Z",
                },
            )
        if payload.dedup_in_flight:
            live = relay_v2_store.find_live_session(norm_hash, target_node_id)
            if live is not None:
                relay_v2_store.add_watcher(live.transfer_id, caller_node_id)
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content={
                        "in_flight": True,
                        "mode": "relay_v2",
                        "transfer_id": live.transfer_id,
                        "status": live.status,
                        "content_hash": norm_hash,
                        "target_node_id": target_node_id,
                        "expires_at": live.expires_at.isoformat() + "Z",
                    },
                )
        if not relay_v2_store.consumer_online(target_node_id):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="target_relay_v2_offline")
        r2_session = await _open_relay_v2_session(
            session,
            file_name=payload.file_name,
            size_bytes=payload.size_bytes,
            content_hash=norm_hash,
            blake3_hash=payload.blake3_hash,
            chunk_size=payload.chunk_size,
            uploader_node_id=caller_node_id,
            target_node_id=target_node_id,
            target_folder=payload.target_folder,
            is_micro_bundle=payload.is_micro_bundle,
            tail_mirror_ratio=payload.tail_mirror_ratio,
            max_providers=payload.max_providers,
            dynamic_routing=payload.dynamic_routing,
        )
    return r2_session.uploader_payload()


class RelayV2FetchRequest(BaseModel):
    content_hash: str = Field(..., min_length=64, max_length=128)
    source_node_id: Optional[str] = Field(default=None, max_length=64)


class RelayV2FetchStartRequest(BaseModel):
    chunk_size: Optional[int] = Field(default=None, ge=256 * 1024, le=16 * 1024 * 1024)
    blake3_hash: Optional[str] = Field(default=None, max_length=128)
    tail_mirror_ratio: float = Field(default=0.10, ge=0.0, le=0.25)
    max_providers: int = Field(default=8, ge=1, le=64)
    dynamic_routing: bool = Field(default=False)


class RelayV2FetchFailRequest(BaseModel):
    error: str = Field(..., min_length=1, max_length=2048)


def _require_fetch_party(principal: TransferRoutePrincipal, fetch, *, source_only: bool = False) -> None:
    if not isinstance(principal, NodePrincipal) or principal.is_admin:
        return
    allowed = {fetch.source_node_id} if source_only else {fetch.source_node_id, fetch.requester_node_id}
    if principal.node_id not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this fetch")


@router.post("/relay-v2/fetch", status_code=status.HTTP_201_CREATED)
async def request_relay_v2_fetch(
    payload: RelayV2FetchRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Ask the storage device holding a verified copy to push it to the calling device over relay-v2."""
    if not isinstance(principal, NodePrincipal) or principal.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="fetch_requires_device")
    caller_node_id = await _require_desktop_uploader(session, principal)
    try:
        norm_hash = normalize_content_hash(payload.content_hash)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    manifest = await FileManifestRepository(session).get_by_content_hash(norm_hash)
    if manifest is None or not _manifest_accessible_to_node(manifest, caller_node_id):
        # Same answer for "missing" and "not yours" so hashes cannot be probed.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File {norm_hash} not found")
    if str(manifest.mime_type or "") == "application/x-fognas-bundle":
        # A micro-bundle lands unpacked; its hash names no single file on the storage device.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="bundle_not_fetchable")

    stmt = (
        select(FileLandingORM)
        .where(
            FileLandingORM.content_hash == norm_hash,
            FileLandingORM.storage_node.is_(True),
            FileLandingORM.node_id != caller_node_id,
            FileLandingORM.stored_path.is_not(None),
        )
        .order_by(FileLandingORM.landed_at.desc())
        .limit(20)
    )
    if payload.source_node_id:
        stmt = stmt.where(FileLandingORM.node_id == payload.source_node_id.strip())
    landings = list((await session.execute(stmt)).scalars().all())
    if not landings:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not_landed_on_storage")
    source = next((row for row in landings if relay_v2_store.consumer_online(row.node_id)), None)
    if source is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="source_relay_v2_offline")
    if not relay_v2_store.consumer_online(caller_node_id):
        # The requesting device must already be polling /relay-v2/pending to receive the session.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="requester_relay_v2_offline")

    fetch = relay_v2_store.create_fetch(
        requester_node_id=caller_node_id,
        source_node_id=source.node_id,
        content_hash=norm_hash,
        size_bytes=int(source.size_bytes or manifest.size_bytes),
        file_name=(manifest.file_name or norm_hash).strip(),
        source_path=str(source.stored_path),
    )
    return relay_v2_store.fetch_status_payload(fetch.fetch_id)


@router.get("/relay-v2/fetch-pending")
async def list_pending_relay_v2_fetches(
    consumer_id: str = Query(..., min_length=1, max_length=64),
    limit: int = Query(default=64, ge=0, le=1000),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
):
    """Claim fetches this storage device should push (each carries the landed file's path)."""
    if isinstance(principal, NodePrincipal) and not principal.is_admin:
        if principal.node_id != consumer_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Consumer may only claim its own relay-v2 fetches",
            )
    relay_v2_store.note_consumer_poll(consumer_id)
    if limit == 0:
        return []
    return [f.source_payload() for f in relay_v2_store.claim_fetches_for_source(consumer_id, limit=limit)]


@router.post("/relay-v2/fetch/{fetch_id}/start", status_code=status.HTTP_201_CREATED)
async def start_relay_v2_fetch(
    fetch_id: str,
    payload: RelayV2FetchStartRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """The source opens the relay session toward the requester and gets its push routes."""
    fetch = relay_v2_store.get_fetch(fetch_id)
    if fetch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 fetch not found")
    _require_fetch_party(principal, fetch, source_only=True)
    if fetch.status != "claimed":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"fetch_not_startable: {fetch.status}")
    if not relay_v2_store.consumer_online(fetch.requester_node_id):
        relay_v2_store.fail_fetch(fetch_id, "requester_relay_v2_offline")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="requester_relay_v2_offline")
    try:
        r2_session = await _open_relay_v2_session(
            session,
            file_name=fetch.file_name,
            size_bytes=fetch.size_bytes,
            content_hash=fetch.content_hash,
            blake3_hash=payload.blake3_hash,
            chunk_size=payload.chunk_size,
            uploader_node_id=fetch.source_node_id,
            target_node_id=fetch.requester_node_id,
            target_folder=None,
            is_micro_bundle=False,
            tail_mirror_ratio=payload.tail_mirror_ratio,
            max_providers=payload.max_providers,
            fetch_id=fetch_id,
            dynamic_routing=payload.dynamic_routing,
        )
    except HTTPException as exc:
        relay_v2_store.fail_fetch(fetch_id, str(exc.detail))
        raise
    relay_v2_store.start_fetch(fetch_id, r2_session.transfer_id)
    return r2_session.uploader_payload()


@router.post("/relay-v2/fetch/{fetch_id}/fail")
async def fail_relay_v2_fetch(
    fetch_id: str,
    payload: RelayV2FetchFailRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
):
    """The source reports it cannot send (file gone or changed); the requester sees the reason."""
    fetch = relay_v2_store.get_fetch(fetch_id)
    if fetch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 fetch not found")
    _require_fetch_party(principal, fetch, source_only=True)
    relay_v2_store.fail_fetch(fetch_id, payload.error)
    return relay_v2_store.fetch_status_payload(fetch_id)


@router.get("/relay-v2/fetch/{fetch_id}")
async def get_relay_v2_fetch(
    fetch_id: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
):
    fetch = relay_v2_store.get_fetch(fetch_id)
    if fetch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 fetch not found")
    _require_fetch_party(principal, fetch)
    return relay_v2_store.fetch_status_payload(fetch_id)


RELAY_V2_LANDING_AUDIT_PAGE = 500


class RelayV2LandingMissing(BaseModel):
    landing_id: str = Field(..., min_length=1, max_length=64)
    reason: Literal["missing", "size_changed"] = "missing"


class RelayV2LandingAuditReport(BaseModel):
    node_id: str = Field(..., min_length=1, max_length=64)
    missing: list[RelayV2LandingMissing] = Field(default_factory=list, max_length=RELAY_V2_LANDING_AUDIT_PAGE)


def _require_own_node(principal: TransferRoutePrincipal, node_id: str) -> None:
    if isinstance(principal, NodePrincipal) and not principal.is_admin and principal.node_id != node_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Node may only audit its own landings")


@router.get("/relay-v2/landings-audit")
async def list_relay_v2_landings_for_audit(
    node_id: str = Query(..., min_length=1, max_length=64),
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=RELAY_V2_LANDING_AUDIT_PAGE, ge=1, le=RELAY_V2_LANDING_AUDIT_PAGE),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Page through the landings recorded on this storage device so it can confirm they still exist.

    Dedup answers "already on the NAS" from these rows; a file the user later moved or deleted
    must stop counting, or a re-upload would be skipped while the NAS no longer has it.
    """
    _require_own_node(principal, node_id)
    rows = (
        await session.execute(
            select(FileLandingORM)
            .where(
                FileLandingORM.node_id == node_id,
                FileLandingORM.stored_path.is_not(None),
                FileLandingORM.id > after_id,
            )
            .order_by(FileLandingORM.id)
            .limit(limit)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": row.id,
                "landing_id": row.landing_id,
                "stored_path": row.stored_path,
                "size_bytes": row.size_bytes,
            }
            for row in rows
        ],
        "next_after_id": rows[-1].id if rows else None,
    }


@router.post("/relay-v2/landings-audit")
async def report_relay_v2_landings_audit(
    payload: RelayV2LandingAuditReport,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Forget landings whose file the storage device no longer holds (moved, deleted or changed)."""
    _require_own_node(principal, payload.node_id)
    ids = sorted({item.landing_id for item in payload.missing})
    removed = 0
    if ids:
        result = await session.execute(
            delete(FileLandingORM).where(
                FileLandingORM.node_id == payload.node_id,
                FileLandingORM.landing_id.in_(ids),
            )
        )
        removed = int(result.rowcount or 0)
        await session.commit()
    return {"removed": removed}


@router.get("/relay-v2/pending")
async def list_pending_relay_v2_sessions(
    consumer_id: str = Query(..., min_length=1, max_length=64),
    worker_id: str = Query(..., min_length=1, max_length=128),
    limit: int = Query(default=64, ge=0, le=1000),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
):
    """Claim immediately available v2 Cut-Through Relay sessions for a Consumer (e.g. Synology NAS)."""
    if isinstance(principal, NodePrincipal) and not principal.is_admin:
        if principal.node_id != consumer_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Consumer may only claim its own relay-v2 sessions",
            )
    relay_v2_store.note_consumer_poll(consumer_id)
    if limit == 0:
        return []
    claimed = relay_v2_store.claim_pending_for_consumer(
        consumer_id,
        worker_id,
        limit=limit,
    )
    return [sess.consumer_payload() for sess in claimed]


@router.post("/relay-v2/{transfer_id}/chunks-ready")
async def report_relay_v2_chunks_ready(
    transfer_id: str,
    payload: RelayV2ChunksReadyRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
):
    """Uploader announces micro-chunks dynamically pushed into provider RAM."""
    sess = relay_v2_store.get(transfer_id)
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
    if isinstance(principal, NodePrincipal) and not principal.is_admin:
        if sess.uploader_node_id and principal.node_id != sess.uploader_node_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only uploader may report ready chunks for a relay-v2 session",
            )
    stats_dict = (
        {pid: st.model_dump() for pid, st in payload.provider_stats.items()}
        if payload.provider_stats
        else None
    )
    res = relay_v2_store.record_ready_chunks(
        transfer_id,
        [(c.chunk_index, c.provider_id) for c in payload.chunks],
        uploader_done=payload.uploader_done,
        provider_stats=stats_dict,
    )
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
    return res


@router.get("/relay-v2/{transfer_id}/chunks-ready")
async def get_relay_v2_chunks_ready(
    transfer_id: str,
    after: int = Query(default=0, ge=0),
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
):
    """Consumer polls dynamically assigned ready (chunk_index, provider_id) pairs."""
    sess = relay_v2_store.get(transfer_id)
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
    if isinstance(principal, NodePrincipal) and not principal.is_admin:
        if principal.node_id not in {sess.target_node_id, sess.uploader_node_id}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to read ready chunks for this relay-v2 session",
            )
        if principal.node_id == sess.target_node_id:
            relay_v2_store.note_consumer_poll(principal.node_id)
    res = relay_v2_store.get_ready_chunks(transfer_id, after=after)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
    return res


@router.get("/relay-v2/{transfer_id}")
async def get_relay_v2_session_status(
    transfer_id: str,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
):
    sess = relay_v2_store.get(transfer_id)
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
    if isinstance(principal, NodePrincipal) and not principal.is_admin:
        if principal.node_id not in {sess.uploader_node_id, sess.target_node_id} | sess.watchers:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this relay session")
    return sess.status_payload()


@router.post("/relay-v2/{transfer_id}/complete")
async def complete_relay_v2_session(
    transfer_id: str,
    payload: RelayV2CompleteRequest,
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Finalize a v2 Cut-Through delivery and record verified NAS landing in `file_landings`."""
    existing = relay_v2_store.get(transfer_id)
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
    if isinstance(principal, NodePrincipal) and not principal.is_admin:
        if principal.node_id != existing.target_node_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only target consumer may complete a relay-v2 session",
            )

    if payload.provider_stats:
        relay_v2_store.record_provider_stats(
            {pid: st.model_dump() for pid, st in payload.provider_stats.items()}
        )

    updated = relay_v2_store.complete_session(
        transfer_id,
        success=payload.success,
        landed_path=payload.landed_path,
        unpacked_files=payload.unpacked_files,
        bytes_transferred=payload.bytes_transferred,
        duration_ms=payload.duration_ms,
        avg_mbps=payload.avg_mbps,
        error=payload.error,
    )
    assert updated is not None

    if updated.status == "landed":
        # Ensure manifest exists & record verified storage landing
        await _ensure_relay_v2_manifest(
            session,
            content_hash=updated.content_hash,
            size_bytes=updated.size_bytes,
            file_name=updated.file_name,
            mime_type="application/x-fognas-bundle" if updated.is_micro_bundle else "application/octet-stream",
            chunk_size=updated.chunk_size,
            created_by=updated.uploader_node_id or updated.target_node_id,
        )

        target_node = await NodeRepository(session).get_by_node_id(updated.target_node_id)
        target_roles = _csv_tokens(target_node.roles if target_node else "")
        is_storage = bool(
            target_node is not None
            and (
                str(target_node.role or "").strip().lower() == "storage"
                or "storage" in target_roles
                or "nas" in _csv_tokens(target_node.tags)
            )
        )
        landing_repo = FileLandingRepository(session)
        if updated.is_micro_bundle and payload.unpacked_entries:
            # A bundle lands as its member files; the bundle hash names no stored file, so each
            # member gets its own manifest + landing (the consumer re-hashed every entry).
            landings = []
            for index, entry in enumerate(payload.unpacked_entries):
                try:
                    entry_hash = normalize_content_hash(entry.content_hash)
                except DesktopUploadError:
                    continue
                await _ensure_relay_v2_manifest(
                    session,
                    content_hash=entry_hash,
                    size_bytes=entry.size_bytes,
                    file_name=posixpath.basename(entry.rel_path)[:256] or None,
                    mime_type="application/octet-stream",
                    chunk_size=None,
                    created_by=updated.uploader_node_id or updated.target_node_id,
                )
                landings.append((f"{transfer_id}.{index}", entry_hash, entry.size_bytes, entry.landed_path))
        else:
            landings = [(transfer_id, updated.content_hash, updated.size_bytes, payload.landed_path)]
        for plan_id, content_hash, size_bytes, stored_path in landings:
            if await landing_repo.get_by_plan_id(plan_id) is not None:
                continue
            session.add(
                FileLandingORM(
                    landing_id=f"lnd_{secrets.token_hex(8)}",
                    plan_id=plan_id,
                    request_id=transfer_id,
                    content_hash=content_hash,
                    node_id=updated.target_node_id,
                    storage_node=is_storage,
                    size_bytes=size_bytes,
                    verification="full_hash",
                    stored_path=stored_path,
                    library_path=stored_path,
                    target_folder=updated.target_folder,
                    landed_at=datetime.utcnow(),
                )
            )
        await session.commit()

    return updated.status_payload()


async def _ensure_relay_v2_manifest(
    session: AsyncSession,
    *,
    content_hash: str,
    size_bytes: int,
    file_name: Optional[str],
    mime_type: str,
    chunk_size: Optional[int],
    created_by: str,
) -> None:
    """Create the content manifest if missing; a concurrent creator of the same hash is fine."""
    manifest_repo = FileManifestRepository(session)
    if await manifest_repo.get_by_content_hash(content_hash) is not None:
        return
    try:
        async with session.begin_nested():
            session.add(
                FileManifestORM(
                    content_hash=content_hash,
                    size_bytes=size_bytes,
                    file_name=file_name,
                    mime_type=mime_type,
                    chunk_size=chunk_size,
                    chunk_hashes_json="[]",
                    created_by=created_by,
                )
            )
    except IntegrityError:
        # Another completion inserted it first; the savepoint rollback keeps our transaction.
        pass


@router.head("/blob/{content_hash:path}", dependencies=[Depends(_require_desktop_v1_route)])
@router.get("/blob/{content_hash:path}", dependencies=[Depends(_require_desktop_v1_route)])
async def serve_desktop_relay_blob(
    content_hash: str,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    range_header: Optional[str] = Header(default=None, alias="Range"),
    plan_id: Optional[str] = Header(default=None, alias="X-VPSAgg-Plan-ID"),
    consumer_id: Optional[str] = Header(default=None, alias="X-VPSAgg-Consumer-ID"),
):
    """Serve staged upload blobs via authenticated HTTP Range (100% compatible with Synology & Desktop receivers)."""
    try:
        norm_hash = normalize_content_hash(content_hash)
    except DesktopUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    blob_file = desktop_upload_store.blob_path(norm_hash)
    if not blob_file.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Staged blob not found")

    size_bytes = blob_file.stat().st_size
    start, end, partial = _parse_single_byte_range(range_header, size_bytes)
    _authorize_blob_request(
        content_hash=norm_hash,
        authorization=authorization,
        plan_id=plan_id,
        consumer_id=consumer_id,
        start=start,
        end=end,
        partial=partial,
        size_bytes=size_bytes,
    )

    content_length = (end - start + 1) if size_bytes > 0 else 0
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Content-Type": "application/octet-stream",
        "ETag": f'"{norm_hash}"',
        "Cache-Control": "no-store",
    }
    status_code = status.HTTP_200_OK
    if partial:
        status_code = status.HTTP_206_PARTIAL_CONTENT
        headers["Content-Range"] = f"bytes {start}-{end}/{size_bytes}"

    if request.method == "HEAD":
        return Response(status_code=status_code, headers=headers)

    def _stream_file():
        remaining = content_length
        with open(blob_file, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                chunk = fh.read(min(_BLOB_STREAM_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(_stream_file(), status_code=status_code, headers=headers, media_type="application/octet-stream")
