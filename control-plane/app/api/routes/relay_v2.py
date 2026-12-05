"""v2 Cut-Through Micro-Chunk Relay API routes (D5, D6, D7, D13).

Canonical prefix: `/api/relay-v2/*`
Backward-compatibility alias (removed in P6): `/api/desktop/relay-v2/*`

Platform traffic orchestration only: zero file manifest / file landing /
desktop business dependencies.
"""
from __future__ import annotations

import asyncio
import json
import os
import posixpath
import re
import secrets
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.data_endpoint_policy import (
    has_reverse_relay_path,
    is_authorized_provider_endpoint_for_node,
    is_reverse_relay_endpoint,
    reverse_relay_base,
)
from app.agent.library_path import TargetFolderError, normalize_target_folder
from app.agent.transfer_auth import issue_upload_token
from app.api.deps import TransferRoutePrincipal, require_admin_or_direct_node
from app.core.config import settings
from app.core.db import get_db
from app.core.enums import EventType, NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.core.node_egress_policy import node_egress_rejection
from app.core.node_tier_policy import is_premium_node, parse_node_tier_policy
from app.core.principal import NodePrincipal
from app.core.rbac import PERMISSION_TRANSFER_READ, PERMISSION_TRANSFER_WRITE
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.node import NodeORM
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.node_repo import NodeRepository
from app.services.client_control_service import (
    check_client_pull_allowed,
    parse_client_policy,
    record_control_event,
)
from app.services.relay_v2_service import (
    RelayV2ProviderBinding,
    RelayV2ValidationError,
    ensure_relay_policy_hydrated,
    normalize_content_hash,
    relay_v2_init_locks,
    relay_v2_policy,
    relay_v2_probe_cache,
    relay_v2_store,
    relay_v2_ttl_seconds,
)

RELAY_V2_PROBE_LIMIT = 64
_UPLOAD_OPT_IN_TAGS = frozenset({"upload_provider", "external_upload_provider"})
_CN_EGRESS_TAG = "allow_cn_egress"
_NAS_VENDOR_TOKENS = ("synology", "sa6400", "dsm", "qnap", "truenas", "unraid")
_DESKTOP_OS_TOKENS = ("windows", "win32", "win64", "macos", "darwin", "macbook", "osx")


def _csv_tokens(raw: Optional[str]) -> set[str]:
    if not raw:
        return set()
    text = str(raw).strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                tokens: set[str] = set()
                for k, v in obj.items():
                    tokens.add(str(k).strip().lower())
                    if isinstance(v, str):
                        tokens.add(v.strip().lower())
                return tokens
        except ValueError:
            pass
    return {item.strip().lower() for item in text.split(",") if item.strip()}


def is_nas_node(node: NodeORM) -> bool:
    tags = _csv_tokens(node.tags)
    roles = _csv_tokens(node.roles)
    role = str(node.role or "").strip().lower()
    os_text = str(node.os_name or "").lower()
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
    return bool(re.search(r"(?<![a-z0-9])nas(?![a-z0-9])", haystack))


def is_client_node(node: NodeORM) -> bool:
    """Return True for registered platform clients (NAS, explicit client/consumer role)."""
    role = str(node.role or "").strip().lower()
    roles = _csv_tokens(node.roles)
    tags = _csv_tokens(node.tags)
    caps = _csv_tokens(node.capabilities)

    if is_nas_node(node):
        return True
    if "client" in roles or role == "client" or "client" in tags:
        return True
    if "consumer" in roles or role == "consumer":
        return True
    if "provider" not in roles and role != "provider":
        if "desktop" in tags or role == "storage" or "storage" in roles or "http_range_consumer" in caps:
            return True
    return False


def is_relay_provider_node(node: NodeORM) -> bool:
    role = str(node.role or "").strip().lower()
    roles = _csv_tokens(node.roles)
    if role == "internal_relay" or "internal_relay" in roles:
        return False
    return role == "provider" or "provider" in roles


def is_relay_provider_candidate(node: NodeORM) -> bool:
    """Return True when an active relay node satisfies egress/role eligibility rules."""
    if not is_relay_provider_node(node):
        return False
    raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
    if raw_status != NodeStatus.ACTIVE.value:
        return False
    if node_egress_rejection(node) is not None:
        return False
    tags = _csv_tokens(node.tags)
    explicit_opt_in = bool(tags & _UPLOAD_OPT_IN_TAGS)
    if "reverse_relay" in tags and not explicit_opt_in:
        return False
    if is_client_node(node):
        allow_user = bool(getattr(settings.transfer, "desktop_upload_allow_user_device_providers", False))
        if not (allow_user or explicit_opt_in):
            return False
    region = str(node.region or "").strip().upper()
    if region == "CN" or region.startswith("CN-"):
        allow_cn = bool(getattr(settings.transfer, "desktop_upload_allow_cn_providers", False))
        if not (allow_cn or (_CN_EGRESS_TAG in tags and explicit_opt_in)):
            return False
    return True


def env_excluded_relay_ids() -> set[str]:
    return {
        tok.strip()
        for tok in os.getenv("CP_RELAY_V2_EXCLUDE_NODES", "").split(",")
        if tok.strip()
    }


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


def _configured_provider_port(node: NodeORM) -> int:
    for token in _csv_tokens(getattr(node, "tags", None)):
        if token.startswith("provider_port="):
            raw = token.split("=", 1)[1].strip()
            if raw.isdigit():
                port = int(raw)
                if 1 <= port <= 65535:
                    return port
    return int(getattr(settings.transfer, "desktop_upload_provider_tls_port", 18444))


def _resolve_provider_base_url(
    node: NodeORM,
    live_endpoint: Optional[str] = None,
) -> Optional[str]:
    allow_loopback_http = settings.environment in {"local", "test"}
    if live_endpoint:
        hint = str(live_endpoint).strip()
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
    port = _configured_provider_port(node)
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
    node: NodeORM, live_endpoint: Optional[str]
) -> Optional[str]:
    if "reverse_relay" in _csv_tokens(node.tags):
        try:
            return reverse_relay_base(settings.data_plane.reverse_relay_origin, node.node_id)
        except ValueError:
            return None
    if live_endpoint and has_reverse_relay_path(live_endpoint):
        return None
    return _resolve_provider_base_url(node, live_endpoint)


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


def _probe_provider_relay_v2_capable(base_url: str, timeout: float = 3.0) -> bool:
    """Return True only when the relay Provider explicitly advertises `relay_v2: true`."""
    cached = relay_v2_probe_cache.get(base_url)
    if cached is not None:
        return cached
    ok = _probe_provider_relay_v2_capable_uncached(base_url, timeout)
    relay_v2_probe_cache.put(base_url, ok)
    return ok


async def _fetch_all_nodes(session: AsyncSession, limit: int = 500) -> list[NodeORM]:
    result = await session.execute(select(NodeORM).limit(limit))
    return list(result.scalars().all())


async def _select_relay_v2_providers(
    session: AsyncSession,
    *,
    desired_count: int = 3,
    size_bytes: int = 0,
) -> list[dict[str, Any]]:
    """Select Top-K healthy, non-drained relay Providers advertising `relay_v2: true`."""
    now = datetime.utcnow()
    stale_after = int(settings.data_plane.stale_after_seconds)
    fresh_cutoff = now - timedelta(seconds=stale_after)

    env_excluded = env_excluded_relay_ids()
    nodes = [
        node
        for node in await _fetch_all_nodes(session, limit=500)
        if is_relay_provider_candidate(node)
        and not bool(getattr(node, "relay_drained", False))
        and node.node_id not in env_excluded
    ]
    if not nodes:
        return []

    authorized_ids = await DataPlaneStatusRepository(session).authorized_provider_ids(
        node.node_id for node in nodes
    )
    if not authorized_ids:
        return []

    eligible_ids = [nid for nid in authorized_ids if nid not in env_excluded]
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

    default_par = relay_v2_policy.snapshot()["default_provider_parallelism_cap"]
    endpoint_ttl = max(stale_after * 2, 180)
    cred_mgr = NodeCredentialManager()
    candidates: list[dict[str, Any]] = []
    for node in nodes:
        if node.node_id not in dp_by_node:
            continue
        policy = parse_node_tier_policy(node)
        if is_premium_node(node, policy) or policy.quota_exhausted:
            continue
        live_endpoint = relay_v2_store.get_provider_endpoint(
            node.node_id,
            max_age_seconds=endpoint_ttl,
            now=now,
        )
        base_url = _resolve_routable_provider_base_url(node, live_endpoint)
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
        raw_rate_limit = getattr(node, "relay_rate_limit_mbps", None)
        node_rate_limit = (
            float(raw_rate_limit)
            if isinstance(raw_rate_limit, (int, float)) and float(raw_rate_limit) > 0.0
            else None
        )
        if node_rate_limit is not None:
            effective_bw = min(effective_bw, node_rate_limit)
        perf_score = relay_v2_store.provider_score(node.node_id, effective_bw, now=now)
        if node_rate_limit is not None:
            perf_score = min(perf_score, node_rate_limit * 20.0)
        raw_rtt = getattr(node, "rtt_ms", None)
        rtt_bucket = int(float(raw_rtt) // 150.0) if isinstance(raw_rtt, (int, float)) and raw_rtt > 0 else 2
        node_par = getattr(node, "relay_parallelism_cap", None)
        par_cap = max(1, min(16, int(node_par))) if isinstance(node_par, int) and node_par > 0 else default_par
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
                "parallelism_cap": par_cap,
                "rate_limit_mbps": node_rate_limit,
            }
        )

    candidates.sort(
        key=lambda item: (item["tier"], item["region_rank"], item["rtt_bucket"], -item["score"], item["node_id"])
    )
    probe_pool = candidates[:RELAY_V2_PROBE_LIMIT]
    if not probe_pool:
        return []
    probe_results = await asyncio.gather(
        *(asyncio.to_thread(_probe_provider_relay_v2_capable, item["base_url"]) for item in probe_pool)
    )
    ready = [item for item, ok in zip(probe_pool, probe_results) if ok]
    return ready[: max(1, desired_count)]


async def _require_client_caller(
    session: AsyncSession,
    principal: TransferRoutePrincipal,
) -> Optional[str]:
    """Allow admin principals or registered client nodes (block relay-only VPS tokens)."""
    if not isinstance(principal, NodePrincipal) or principal.is_admin or not principal.node_id:
        return None
    caller_node_id = str(principal.node_id)
    node = await NodeRepository(session).get_by_node_id(caller_node_id)
    if node is None or not is_client_node(node):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only registered platform clients or administrators may initiate relay-v2 sessions",
        )
    return caller_node_id


async def _resolve_target_client(
    session: AsyncSession,
    *,
    requested_target_id: Optional[str],
) -> Optional[str]:
    nodes = await _fetch_all_nodes(session, limit=500)
    clients = [n for n in nodes if is_client_node(n)]
    if requested_target_id:
        wanted = requested_target_id.strip()
        if any(n.node_id == wanted for n in clients):
            return wanted
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Registered target client {wanted} not found",
        )
    clients.sort(key=lambda n: (0 if is_nas_node(n) else 1, str(n.node_id or "").lower()))
    return clients[0].node_id if clients else None


def _validate_source_path(raw: str) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned or "\x00" in cleaned or len(cleaned) > 1024:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_source_path")
    parts = [seg for seg in cleaned.replace("\\", "/").split("/") if seg]
    if any(seg == ".." for seg in parts):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="source_path_traversal_forbidden")
    return cleaned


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


class RelayV2ChunksAckedRequest(BaseModel):
    chunk_indices: list[int] = Field(default_factory=list, max_length=4096)


class RelayV2InitRequest(BaseModel):
    file_name: str = Field(..., min_length=1, max_length=255)
    size_bytes: int = Field(..., ge=1, le=500 * 1024**3)
    content_hash: str = Field(..., min_length=64, max_length=128)
    blake3_hash: Optional[str] = Field(default=None, max_length=128)
    chunk_size: Optional[int] = Field(default=None, ge=256 * 1024, le=16 * 1024 * 1024)
    target_node_id: Optional[str] = Field(default=None, max_length=64)
    target_folder: Optional[str] = Field(default=None, max_length=255)
    is_micro_bundle: bool = Field(default=False)
    tail_mirror_ratio: Optional[float] = Field(default=None, ge=0.0, le=0.25)
    max_providers: Optional[int] = Field(default=None, ge=1, le=64)
    dynamic_routing: bool = Field(default=False)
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


class RelayV2TransferCreateRequest(BaseModel):
    """D7: client-to-client transfer request."""

    source_node_id: str = Field(..., min_length=1, max_length=64)
    target_node_id: str = Field(..., min_length=1, max_length=64)
    source_path: str = Field(..., min_length=1, max_length=1024)
    file_name: Optional[str] = Field(default=None, max_length=255)
    size_bytes: Optional[int] = Field(default=None, ge=1, le=500 * 1024**3)
    content_hash: Optional[str] = Field(default=None, min_length=64, max_length=128)
    target_folder: Optional[str] = Field(default=None, max_length=255)

    @field_validator("target_folder", mode="before")
    @classmethod
    def _validate_target_folder(cls, value: Any) -> Optional[str]:
        if value is None or value == "":
            return None
        try:
            return normalize_target_folder(value)
        except TargetFolderError as exc:
            raise ValueError(str(exc)) from None


class RelayV2TransferStartRequest(BaseModel):
    size_bytes: Optional[int] = Field(default=None, ge=1, le=500 * 1024**3)
    content_hash: Optional[str] = Field(default=None, min_length=64, max_length=128)
    file_name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    chunk_size: Optional[int] = Field(default=None, ge=256 * 1024, le=16 * 1024 * 1024)
    blake3_hash: Optional[str] = Field(default=None, max_length=128)
    tail_mirror_ratio: Optional[float] = Field(default=None, ge=0.0, le=0.25)
    max_providers: Optional[int] = Field(default=None, ge=1, le=64)
    dynamic_routing: bool = Field(default=False)


class RelayV2TransferFailRequest(BaseModel):
    error: str = Field(..., min_length=1, max_length=2048)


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
    tail_mirror_ratio: Optional[float],
    max_providers: Optional[int],
    fetch_id: Optional[str] = None,
    dynamic_routing: bool = False,
):
    """Pick relay providers, enforce global/per-node concurrency & rate policies, mint tokens, and open session."""
    policy_snap = await ensure_relay_policy_hydrated(session)
    policy_max_prov = int(policy_snap["default_max_providers"])
    effective_max_providers = (
        min(int(max_providers), policy_max_prov)
        if max_providers is not None
        else policy_max_prov
    )
    effective_tail_ratio = (
        float(tail_mirror_ratio)
        if tail_mirror_ratio is not None
        else float(policy_snap["default_tail_mirror_ratio"])
    )
    global_rate_limit = policy_snap.get("global_rate_limit_mbps")

    selected = await _select_relay_v2_providers(
        session,
        desired_count=max(1, effective_max_providers),
        size_bytes=size_bytes,
    )
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="no_relay_v2_providers",
        )

    per_provider_global_share = (
        max(1.0, float(global_rate_limit) / len(selected))
        if isinstance(global_rate_limit, (int, float)) and float(global_rate_limit) > 0.0
        else None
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
        node_limit = prov.get("rate_limit_mbps")
        effective_rate: Optional[float] = None
        if node_limit is not None and per_provider_global_share is not None:
            effective_rate = round(min(float(node_limit), per_provider_global_share), 2)
        elif node_limit is not None:
            effective_rate = round(float(node_limit), 2)
        elif per_provider_global_share is not None:
            effective_rate = round(per_provider_global_share, 2)
        bindings.append(
            RelayV2ProviderBinding(
                provider_id=prov["node_id"],
                base_url=prov["base_url"],
                parallelism_cap=int(prov.get("parallelism_cap", 4)),
                relay_put_token=put_tok,
                relay_get_token=get_tok,
                relay_ack_token=ack_tok,
                expires_at=expires_iso,
                rate_limit_mbps=effective_rate,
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
        tail_mirror_ratio=effective_tail_ratio,
        ttl_seconds=ttl_seconds,
        transfer_id=transfer_id,
        fetch_id=fetch_id,
        dynamic_routing=dynamic_routing,
        provider_weights=provider_weights,
    )


async def create_client_transfer_job(
    session: AsyncSession,
    *,
    source_node_id: str,
    target_node_id: str,
    source_path: str,
    actor: str,
    file_name: Optional[str] = None,
    size_bytes: Optional[int] = None,
    content_hash: Optional[str] = None,
    target_folder: Optional[str] = None,
) -> dict[str, Any]:
    """Validate and create a D7 client-to-client relay-v2 transfer job."""
    src_id = source_node_id.strip()
    dst_id = target_node_id.strip()
    if src_id == dst_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="source_and_target_must_differ",
        )
    clean_path = _validate_source_path(source_path)
    norm_hash = ""
    if content_hash:
        try:
            norm_hash = normalize_content_hash(content_hash)
        except RelayV2ValidationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    node_repo = NodeRepository(session)
    src_node = await node_repo.get_by_node_id(src_id)
    dst_node = await node_repo.get_by_node_id(dst_id)
    if src_node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Source client {src_id} not found")
    if dst_node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Target client {dst_id} not found")
    if not is_client_node(src_node) or not is_client_node(dst_node):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Both source and target must be registered platform clients",
        )

    # Cross-client pull protection (#5): another client pulling files from `src_node`
    # must satisfy `src_node`'s `allowed_pull_prefixes` / `allowed_pull_requesters` policy.
    if actor.startswith("node:") and actor != f"node:{src_id}":
        requester_id = actor.removeprefix("node:")
        deny_code = check_client_pull_allowed(
            src_node.tags,
            requester_node_id=requester_id,
            source_path=clean_path,
        )
        if deny_code is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": deny_code,
                    "message": f"Cross-client pull from {src_id} denied by source pull policy ({deny_code})",
                },
            )

    if not relay_v2_store.consumer_online(src_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="source_relay_v2_offline")
    if not relay_v2_store.consumer_online(dst_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="target_relay_v2_offline")
    if relay_v2_store.consumer_paused(dst_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="target_receive_paused")

    inferred_name = (file_name or posixpath.basename(clean_path.replace("\\", "/")) or "transfer.bin").strip()
    job = relay_v2_store.create_fetch(
        requester_node_id=dst_id,
        source_node_id=src_id,
        content_hash=norm_hash,
        size_bytes=int(size_bytes or 0),
        file_name=inferred_name[:255],
        source_path=clean_path,
        target_folder=target_folder,
        initiated_by=actor,
    )
    await record_control_event(
        session,
        event_type=EventType.CLIENT_TRANSFER_CREATED,
        source=actor,
        target=dst_id,
        payload={
            "transfer_job_id": job.fetch_id,
            "source_node_id": src_id,
            "target_node_id": dst_id,
            "file_name": job.file_name,
        },
    )
    await session.commit()
    payload = relay_v2_store.fetch_status_payload(job.fetch_id)
    assert payload is not None
    return payload


def _require_transfer_party(principal: TransferRoutePrincipal, fetch, *, source_only: bool = False) -> None:
    if not isinstance(principal, NodePrincipal) or principal.is_admin:
        return
    allowed = {fetch.source_node_id} if source_only else {fetch.source_node_id, fetch.requester_node_id}
    if principal.node_id not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this transfer")


def _register_routes(target_router: APIRouter) -> None:
    @target_router.post("/init", status_code=status.HTTP_201_CREATED)
    async def init_relay_v2_session(
        payload: RelayV2InitRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """Open a zero-assemble v2 Cut-Through Micro-Chunk Relay pipeline between clients."""
        caller_node_id = await _require_client_caller(session, principal)
        try:
            norm_hash = normalize_content_hash(payload.content_hash)
        except RelayV2ValidationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

        target_node_id = await _resolve_target_client(
            session,
            requested_target_id=payload.target_node_id,
        )
        if not target_node_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="no_target_client")

        # D13: serialize concurrent inits for the same (content, target) so duplicates share one live session.
        # D6: platform holds no file index/landings — no already_landed DB check.
        async with relay_v2_init_locks.hold((norm_hash, target_node_id)):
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
            if relay_v2_store.consumer_paused(target_node_id):
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="target_receive_paused")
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

    @target_router.get("/sessions")
    async def list_relay_v2_sessions(
        status_filter: Optional[str] = Query(default=None, alias="status", max_length=32),
        limit: int = Query(default=100, ge=1, le=500),
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
        ),
    ):
        """List active and recent relay-v2 sessions for traffic orchestration monitoring."""
        sessions = relay_v2_store.list_sessions(status_filter=status_filter, limit=limit)
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            sessions = [
                s
                for s in sessions
                if principal.node_id in {s.get("uploader_node_id"), s.get("target_node_id")}
            ]
        return {
            "sessions": sessions,
            "provider_perf": relay_v2_store.provider_perf_snapshot(),
            "policy": relay_v2_policy.snapshot(),
        }

    @target_router.post("/transfers", status_code=status.HTTP_201_CREATED)
    async def create_relay_v2_transfer(
        payload: RelayV2TransferCreateRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """D7: Initiate a client-to-client transfer (callable by admin, source client, or target client)."""
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            caller_id = str(principal.node_id or "")
            if caller_id not in {payload.source_node_id.strip(), payload.target_node_id.strip()}:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Client may only initiate transfers where it is source or target",
                )
            caller_node = await NodeRepository(session).get_by_node_id(caller_id)
            if caller_node is None or not is_client_node(caller_node):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Client role required")
            _, allowed_actions = parse_client_policy(caller_node.tags)
            if "transfer" not in allowed_actions:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Client action 'transfer' is disallowed by policy",
                )
            actor = f"node:{caller_id}"
        else:
            actor = getattr(principal, "actor_id", "admin")

        return await create_client_transfer_job(
            session,
            source_node_id=payload.source_node_id,
            target_node_id=payload.target_node_id,
            source_path=payload.source_path,
            actor=actor,
            file_name=payload.file_name,
            size_bytes=payload.size_bytes,
            content_hash=payload.content_hash,
            target_folder=payload.target_folder,
        )

    @target_router.get("/transfers")
    async def list_relay_v2_transfers(
        limit: int = Query(default=100, ge=1, le=500),
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
        ),
    ):
        node_filter = (
            str(principal.node_id)
            if isinstance(principal, NodePrincipal) and not principal.is_admin
            else None
        )
        return {"transfers": relay_v2_store.list_fetches(node_id=node_filter, limit=limit)}

    @target_router.get("/send-pending")
    @target_router.get("/fetch-pending", include_in_schema=False)
    async def list_pending_relay_v2_sends(
        consumer_id: str = Query(..., min_length=1, max_length=64),
        limit: int = Query(default=64, ge=0, le=1000),
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
        ),
    ):
        """Claim client-to-client transfer jobs this source client should push."""
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            if principal.node_id != consumer_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Client may only claim its own relay-v2 send jobs",
                )
        relay_v2_store.note_consumer_poll(consumer_id)
        if limit == 0:
            return []
        return [f.source_payload() for f in relay_v2_store.claim_fetches_for_source(consumer_id, limit=limit)]

    @target_router.post("/transfers/{fetch_id}/start", status_code=status.HTTP_201_CREATED)
    @target_router.post("/fetch/{fetch_id}/start", status_code=status.HTTP_201_CREATED, include_in_schema=False)
    async def start_relay_v2_transfer(
        fetch_id: str,
        payload: RelayV2TransferStartRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
        session: AsyncSession = Depends(get_db),
    ):
        """Source client opens the relay-v2 session toward the target client and receives push routes."""
        fetch = relay_v2_store.get_fetch(fetch_id)
        if fetch is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 transfer not found")
        _require_transfer_party(principal, fetch, source_only=True)
        if fetch.status != "claimed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"transfer_not_startable: {fetch.status}",
            )
        if not relay_v2_store.consumer_online(fetch.requester_node_id):
            relay_v2_store.fail_fetch(fetch_id, "target_relay_v2_offline")
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="target_relay_v2_offline")
        if relay_v2_store.consumer_paused(fetch.requester_node_id):
            relay_v2_store.fail_fetch(fetch_id, "target_receive_paused")
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="target_receive_paused")

        effective_size = int(payload.size_bytes or fetch.size_bytes or 0)
        if effective_size <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="size_bytes is required to start transfer",
            )
        raw_hash = payload.content_hash or fetch.content_hash
        if not raw_hash:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="content_hash is required to start transfer",
            )
        try:
            norm_hash = normalize_content_hash(raw_hash)
        except RelayV2ValidationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        effective_name = (payload.file_name or fetch.file_name or "transfer.bin").strip()[:255]
        relay_v2_store.update_fetch_metadata(
            fetch_id,
            size_bytes=effective_size,
            content_hash=norm_hash,
            file_name=effective_name,
        )

        try:
            r2_session = await _open_relay_v2_session(
                session,
                file_name=effective_name,
                size_bytes=effective_size,
                content_hash=norm_hash,
                blake3_hash=payload.blake3_hash,
                chunk_size=payload.chunk_size,
                uploader_node_id=fetch.source_node_id,
                target_node_id=fetch.requester_node_id,
                target_folder=fetch.target_folder,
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

    @target_router.post("/transfers/{fetch_id}/heartbeat")
    async def heartbeat_relay_v2_transfer(
        fetch_id: str,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
    ):
        """Source client keeps a claimed transfer alive while hashing a large local file."""
        fetch = relay_v2_store.get_fetch(fetch_id)
        if fetch is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 transfer not found")
        _require_transfer_party(principal, fetch, source_only=True)
        if fetch.status != "claimed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"transfer_not_claimed: {fetch.status}",
            )
        relay_v2_store.heartbeat_fetch(fetch_id)
        return relay_v2_store.fetch_status_payload(fetch_id)

    @target_router.post("/transfers/{fetch_id}/fail")
    @target_router.post("/fetch/{fetch_id}/fail", include_in_schema=False)
    async def fail_relay_v2_transfer(
        fetch_id: str,
        payload: RelayV2TransferFailRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
    ):
        """Source client reports it cannot send the file."""
        fetch = relay_v2_store.get_fetch(fetch_id)
        if fetch is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 transfer not found")
        _require_transfer_party(principal, fetch, source_only=True)
        relay_v2_store.fail_fetch(fetch_id, payload.error)
        return relay_v2_store.fetch_status_payload(fetch_id)

    @target_router.get("/transfers/{fetch_id}")
    @target_router.get("/fetch/{fetch_id}", include_in_schema=False)
    async def get_relay_v2_transfer(
        fetch_id: str,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
        ),
    ):
        fetch = relay_v2_store.get_fetch(fetch_id)
        if fetch is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 transfer not found")
        _require_transfer_party(principal, fetch)
        return relay_v2_store.fetch_status_payload(fetch_id)

    @target_router.get("/pending")
    async def list_pending_relay_v2_sessions(
        consumer_id: str = Query(..., min_length=1, max_length=64),
        worker_id: str = Query(..., min_length=1, max_length=128),
        limit: int = Query(default=64, ge=0, le=1000),
        paused: Optional[bool] = Query(default=None),
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
        ),
    ):
        """Claim incoming v2 Cut-Through Relay sessions for a receiving client."""
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            if principal.node_id != consumer_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Client may only claim its own relay-v2 sessions",
                )
        relay_v2_store.note_consumer_poll(consumer_id, paused=paused)
        if limit == 0 or paused is True:
            return []
        claimed = relay_v2_store.claim_pending_for_consumer(
            consumer_id,
            worker_id,
            limit=limit,
        )
        return [sess.consumer_payload() for sess in claimed]

    @target_router.post("/{transfer_id}/chunks-ready")
    async def report_relay_v2_chunks_ready(
        transfer_id: str,
        payload: RelayV2ChunksReadyRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
    ):
        """Uploader announces micro-chunks dynamically pushed into relay RAM."""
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

    @target_router.post("/{transfer_id}/chunks-acked")
    async def report_relay_v2_chunks_acked(
        transfer_id: str,
        payload: RelayV2ChunksAckedRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
    ):
        """Receiver acknowledges chunk indices already downloaded & staged locally."""
        sess = relay_v2_store.get(transfer_id)
        if sess is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            if principal.node_id != sess.target_node_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only target client may acknowledge downloaded chunks",
                )
        res = relay_v2_store.record_acked_chunks(transfer_id, payload.chunk_indices)
        if res is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
        return res

    @target_router.get("/{transfer_id}/chunks-ready")
    async def get_relay_v2_chunks_ready(
        transfer_id: str,
        after: int = Query(default=0, ge=0),
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
        ),
    ):
        """Receiver polls dynamically assigned ready (chunk_index, provider_id) pairs."""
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

    @target_router.post("/{transfer_id}/chunks-acked")
    async def report_relay_v2_chunks_acked(
        transfer_id: str,
        payload: RelayV2ChunksAckedRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
    ):
        """Receiver acknowledges chunk indices already downloaded & staged locally."""
        sess = relay_v2_store.get(transfer_id)
        if sess is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            if principal.node_id != sess.target_node_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only target client may acknowledge downloaded chunks",
                )
        res = relay_v2_store.record_acked_chunks(transfer_id, payload.chunk_indices)
        if res is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
        return res

    @target_router.post("/{transfer_id}/complete")
    async def complete_relay_v2_session(
        transfer_id: str,
        payload: RelayV2CompleteRequest,
        principal: TransferRoutePrincipal = Depends(
            require_admin_or_direct_node(PERMISSION_TRANSFER_WRITE)
        ),
    ):
        """Finalize a v2 Cut-Through delivery (idempotent; platform does not index files)."""
        existing = relay_v2_store.get(transfer_id)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relay v2 session not found")
        if isinstance(principal, NodePrincipal) and not principal.is_admin:
            if principal.node_id != existing.target_node_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only target client may complete a relay-v2 session",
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
        return updated.status_payload()

    @target_router.api_route(
        "/landings-audit",
        methods=["GET", "POST"],
        include_in_schema=False,
    )
    async def landings_audit_removed():
        """D6: platform no longer indexes landings; return explicit 404 instead of matching /{transfer_id}."""
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="landings_audit_removed")

    @target_router.get("/{transfer_id}")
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
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Not authorized for this relay session",
                )
        return sess.status_payload()


router = APIRouter(prefix="/relay-v2", tags=["relay-v2"])
legacy_router = APIRouter(
    prefix="/desktop/relay-v2",
    tags=["relay-v2-legacy"],
    include_in_schema=False,
)
_register_routes(router)
_register_routes(legacy_router)
