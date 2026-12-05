"""v2 Cut-Through Micro-Chunk Relay session orchestration (zero-assemble live pipeline).

Desktop (`fognas-sidecar`) pushes 2–8 MiB micro-chunks directly into bounded RAM rings
on Top-K Rust `fognas-provider` nodes while Synology NAS (`fognas-consumer`) claims the
session immediately and pulls chunks via live long-polling (`wait_ms`), evicting each
chunk right after commit.

Key properties:
- 0% inter-VPS full-file replication and 0s blocking `/assemble` delay.
- Last 10% tail micro-chunks are dual-mirrored across the top 2 providers so tail
  racing never stalls on a single slow VPS.
- Strict capability separation: uploader receives only `relay_put` tokens; consumer
  receives only `relay_get` + `relay_ack` tokens.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

_SHA256_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
logger = logging.getLogger(__name__)


class RelayV2ValidationError(ValueError):
    """Domain validation error for relay-v2 payloads."""

    def __init__(self, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


def normalize_content_hash(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if not _SHA256_RE.fullmatch(value):
        raise RelayV2ValidationError(
            "content_hash must match sha256:<64 hex chars>",
            status_code=422,
        )
    return value

MIB = 1024 * 1024
DEFAULT_RELAY_V2_TTL_SECONDS = 1800
MAX_RELAY_V2_TTL_SECONDS = 86400
# Session/token lifetime assumes the slowest link we still want to finish on.
RELAY_V2_MIN_RATE_BYTES_PER_SECOND = 1 * MIB
# Per-chunk lifetime on the provider (provider clamps to its own 3600s ceiling);
# covers a NAS that claims late or briefly drops off mid-transfer.
RELAY_V2_CHUNK_TTL_SECONDS = 3600
DEFAULT_RELAY_V2_LEASE_SECONDS = 120
MAX_RELAY_V2_SESSIONS = 8192
TERMINAL_RELAY_V2_STATUSES = frozenset({"landed", "failed"})
# A relay-v2 consumer polls `/relay-v2/pending` every few seconds (with limit=0 while all of
# its batch slots are busy), so silence this long means nothing will pull the chunks.
RELAY_V2_CONSUMER_STALE_SECONDS = 90
# Fetch (storage device -> requesting device): the source consumer claims a queued fetch on
# its next poll and opens the relay session right after; silence this long means it never will.
RELAY_V2_FETCH_CLAIM_SECONDS = 120
RELAY_V2_FETCH_START_SECONDS = 300
RELAY_V2_FETCH_RETAIN_SECONDS = 86400
MAX_RELAY_V2_FETCHES = 4096
PROVIDER_PERF_DECAY_SECONDS = 1800
PROVIDER_PERF_EWMA_ALPHA = 0.35
PROVIDER_PERF_SCORE_SCALE = 20.0
LIVE_RELAY_V2_STATUSES = frozenset({"streaming", "claimed"})
# Every init probes candidate providers' /agent/health; a batch of thousands of files must not
# turn into thousands x 24 probes. A failed probe is retried sooner so a recovered node returns.
PROVIDER_PROBE_OK_TTL_SECONDS = 60.0
PROVIDER_PROBE_FAIL_TTL_SECONDS = 15.0


class ProviderProbeCache:
    """Short-lived memo of `relay_v2: true` probe results keyed by provider base URL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._results: dict[str, tuple[bool, float]] = {}

    def get(self, base_url: str, *, now: Optional[float] = None) -> Optional[bool]:
        ts = time.monotonic() if now is None else now
        with self._lock:
            hit = self._results.get(base_url)
        if hit is None:
            return None
        ok, at = hit
        ttl = PROVIDER_PROBE_OK_TTL_SECONDS if ok else PROVIDER_PROBE_FAIL_TTL_SECONDS
        return ok if ts - at < ttl else None

    def put(self, base_url: str, ok: bool, *, now: Optional[float] = None) -> None:
        with self._lock:
            self._results[base_url] = (bool(ok), time.monotonic() if now is None else now)

    def clear(self) -> None:
        with self._lock:
            self._results.clear()


class KeyedAsyncLocks:
    """One asyncio.Lock per key, dropped once nobody holds or waits on it."""

    def __init__(self) -> None:
        self._locks: dict[Any, tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def hold(self, key: Any):
        lock, users = self._locks.get(key, (None, 0))
        if lock is None:
            lock = asyncio.Lock()
        self._locks[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._locks[key]
            if users <= 1:
                self._locks.pop(key, None)
            else:
                self._locks[key] = (lock, users - 1)


@dataclass
class ProviderPerfSample:
    """Rolling EWMA throughput & failure observation for one relay provider."""

    ewma_mbps: float
    ewma_fail_rate: float
    samples: int
    updated_at: datetime


def relay_v2_ttl_seconds(size_bytes: int) -> int:
    """Session + capability-token lifetime scaled to file size (fixed 30 min broke >~20 GB uploads)."""
    transfer_budget = math.ceil(max(0, int(size_bytes)) / RELAY_V2_MIN_RATE_BYTES_PER_SECOND)
    return max(
        DEFAULT_RELAY_V2_TTL_SECONDS,
        min(MAX_RELAY_V2_TTL_SECONDS, DEFAULT_RELAY_V2_TTL_SECONDS + transfer_budget),
    )


def adaptive_micro_chunk_size(size_bytes: int) -> int:
    """Match Rust `fognas_proto::hash::adaptive_micro_chunk_size`."""
    if size_bytes <= 64 * MIB:
        return 2 * MIB
    if size_bytes <= 1024 * MIB:
        return 4 * MIB
    return 8 * MIB


@dataclass
class RelayV2ProviderBinding:
    provider_id: str
    base_url: str
    parallelism_cap: int
    relay_put_token: str
    relay_get_token: str
    relay_ack_token: str
    expires_at: str
    rate_limit_mbps: Optional[float] = None


@dataclass
class RelayV2ChunkRoute:
    chunk_index: int
    offset: int
    length: int
    provider_ids: list[str]
    tail_mirrored: bool = False


@dataclass
class RelayV2Session:
    transfer_id: str
    file_name: str
    size_bytes: int
    content_hash: str
    blake3_hash: Optional[str]
    chunk_size: int
    total_chunks: int
    uploader_node_id: Optional[str]
    target_node_id: str
    target_folder: Optional[str]
    is_micro_bundle: bool
    providers: list[RelayV2ProviderBinding]
    chunk_routes: list[RelayV2ChunkRoute]
    status: str = "streaming"
    claimed_by: Optional[str] = None
    claimed_at: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    expires_at: datetime = field(
        default_factory=lambda: datetime.utcnow() + timedelta(seconds=DEFAULT_RELAY_V2_TTL_SECONDS)
    )
    landed_path: Optional[str] = None
    unpacked_files: list[str] = field(default_factory=list)
    bytes_transferred: int = 0
    duration_ms: int = 0
    avg_mbps: float = 0.0
    error: Optional[str] = None
    fetch_id: Optional[str] = None
    dynamic_routing: bool = False
    ready_chunks: list[dict[str, Any]] = field(default_factory=list)
    ready_set: set[tuple[int, str]] = field(default_factory=set)
    acked_chunks: set[int] = field(default_factory=set)
    uploader_done: bool = False
    # Devices whose own init was answered with this in-flight session; they may read its status.
    watchers: set[str] = field(default_factory=set)

    def uploader_payload(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "mode": "relay_v2",
            "file_name": self.file_name,
            "size_bytes": self.size_bytes,
            "content_hash": self.content_hash,
            "blake3_hash": self.blake3_hash,
            "chunk_size": self.chunk_size,
            "total_chunks": self.total_chunks,
            "target_node_id": self.target_node_id,
            "target_folder": self.target_folder,
            "is_micro_bundle": self.is_micro_bundle,
            "dynamic_routing": self.dynamic_routing,
            "status": self.status,
            "expires_at": self.expires_at.isoformat() + "Z",
            "relay_chunk_ttl_seconds": RELAY_V2_CHUNK_TTL_SECONDS,
            "tail_mirrored_chunks": sum(1 for r in self.chunk_routes if r.tail_mirrored),
            "providers": [
                {
                    "provider_id": p.provider_id,
                    "put_url_template": f"{p.base_url.rstrip('/')}/agent/v2/relay/{self.transfer_id}/chunks/{{chunk_index}}",
                    "parallelism_cap": p.parallelism_cap,
                    **(
                        {"rate_limit_mbps": p.rate_limit_mbps}
                        if p.rate_limit_mbps is not None
                        else {}
                    ),
                    "relay_put_token": p.relay_put_token,
                    "expires_at": p.expires_at,
                }
                for p in self.providers
            ],
            "chunk_routes": [
                {
                    "chunk_index": r.chunk_index,
                    "offset": r.offset,
                    "length": r.length,
                    "provider_ids": list(r.provider_ids),
                    "tail_mirrored": r.tail_mirrored,
                }
                for r in self.chunk_routes
            ],
        }

    def consumer_payload(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "file_name": self.file_name,
            "size_bytes": self.size_bytes,
            "content_hash": self.content_hash,
            "blake3_hash": self.blake3_hash,
            "chunk_size": self.chunk_size,
            "total_chunks": self.total_chunks,
            "target_node_id": self.target_node_id,
            "target_folder": self.target_folder,
            "is_micro_bundle": self.is_micro_bundle,
            "dynamic_routing": self.dynamic_routing,
            "status": self.status,
            "claimed_by": self.claimed_by,
            "fetch_id": self.fetch_id,
            "providers": [
                {
                    "provider_id": p.provider_id,
                    "get_url_template": f"{p.base_url.rstrip('/')}/agent/v2/relay/{self.transfer_id}/chunks/{{chunk_index}}",
                    "delete_url_template": f"{p.base_url.rstrip('/')}/agent/v2/relay/{self.transfer_id}/chunks/{{chunk_index}}",
                    "parallelism_cap": p.parallelism_cap,
                    **(
                        {"rate_limit_mbps": p.rate_limit_mbps}
                        if p.rate_limit_mbps is not None
                        else {}
                    ),
                    "relay_get_token": p.relay_get_token,
                    "relay_ack_token": p.relay_ack_token,
                    "expires_at": p.expires_at,
                }
                for p in self.providers
            ],
            "chunk_routes": [
                {
                    "chunk_index": r.chunk_index,
                    "offset": r.offset,
                    "length": r.length,
                    "provider_ids": list(r.provider_ids),
                    "tail_mirrored": r.tail_mirrored,
                }
                for r in self.chunk_routes
            ],
        }

    def status_payload(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "file_name": self.file_name,
            "size_bytes": self.size_bytes,
            "content_hash": self.content_hash,
            "target_node_id": self.target_node_id,
            "target_folder": self.target_folder,
            "dynamic_routing": self.dynamic_routing,
            "ready_chunks_count": len(self.ready_chunks),
            "uploader_done": self.uploader_done,
            "status": self.status,
            "landed_path": self.landed_path,
            "unpacked_files": list(self.unpacked_files),
            "bytes_transferred": self.bytes_transferred,
            "duration_ms": self.duration_ms,
            "avg_mbps": self.avg_mbps,
            "error": self.error,
            "fetch_id": self.fetch_id,
        }


@dataclass
class RelayV2Fetch:
    """A client-to-client transfer job: source client pushes a local file to target client over relay-v2."""

    fetch_id: str
    requester_node_id: str
    source_node_id: str
    content_hash: str
    size_bytes: int
    file_name: str
    source_path: str
    target_folder: Optional[str] = None
    initiated_by: Optional[str] = None
    allowed_pull_prefixes: Optional[list[str]] = None
    status: str = "queued"  # queued -> claimed -> sending -> landed | failed
    created_at: datetime = field(default_factory=datetime.utcnow)
    claimed_at: Optional[datetime] = None
    last_heartbeat_at: Optional[datetime] = None
    transfer_id: Optional[str] = None
    error: Optional[str] = None
    finished_at: Optional[datetime] = None
    attempts: int = 0
    max_attempts: int = 2

    def source_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "fetch_id": self.fetch_id,
            "transfer_job_id": self.fetch_id,
            "content_hash": self.content_hash,
            "size_bytes": self.size_bytes,
            "file_name": self.file_name,
            "source_path": self.source_path,
            "requester_node_id": self.requester_node_id,
            "target_node_id": self.requester_node_id,
            "target_folder": self.target_folder,
        }
        if self.allowed_pull_prefixes is not None:
            out["allowed_pull_prefixes"] = list(self.allowed_pull_prefixes)
        return out


def build_chunk_routes(
    *,
    size_bytes: int,
    chunk_size: int,
    provider_ids: list[str],
    tail_mirror_ratio: float = 0.10,
    provider_weights: Optional[dict[str, float]] = None,
) -> list[RelayV2ChunkRoute]:
    """Stripe micro-chunks across Top-K providers (weighted SWRR when measured) with tail mirroring."""
    if not provider_ids:
        raise ValueError("at least one provider_id is required")
    total_chunks = max(1, math.ceil(size_bytes / chunk_size))
    mirror_count = 0
    if len(provider_ids) >= 2 and total_chunks >= 2 and tail_mirror_ratio > 0:
        mirror_count = max(1, min(total_chunks, math.ceil(total_chunks * min(tail_mirror_ratio, 0.25))))
    mirror_start = total_chunks - mirror_count

    use_swrr = bool(provider_weights) and len(provider_ids) >= 2
    weights = (
        [max(0.5, float(provider_weights.get(pid, 1.0))) for pid in provider_ids]
        if use_swrr and provider_weights is not None
        else []
    )
    total_weight = sum(weights) if weights else 0.0
    swrr_current = [0.0 for _ in provider_ids]

    routes: list[RelayV2ChunkRoute] = []
    for idx in range(total_chunks):
        offset = idx * chunk_size
        length = min(chunk_size, max(0, size_bytes - offset))
        if use_swrr and total_weight > 0.0:
            best_i = 0
            best_val = -1e18
            for i in range(len(provider_ids)):
                swrr_current[i] += weights[i]
                if swrr_current[i] > best_val:
                    best_val = swrr_current[i]
                    best_i = i
            swrr_current[best_i] -= total_weight
            primary = provider_ids[best_i]
        else:
            primary = provider_ids[idx % len(provider_ids)]
        if idx >= mirror_start and len(provider_ids) >= 2:
            # Dual-mirror tail chunk onto primary + fastest distinct peer (prefer provider_ids[0]/[1])
            secondary = provider_ids[0] if primary != provider_ids[0] else provider_ids[1]
            assigned = [primary, secondary]
            mirrored = True
        else:
            assigned = [primary]
            mirrored = False
        routes.append(
            RelayV2ChunkRoute(
                chunk_index=idx,
                offset=offset,
                length=length,
                provider_ids=assigned,
                tail_mirrored=mirrored,
            )
        )
    return routes


class RelayV2SessionStore:
    """Thread-safe in-memory coordinator for live v2 Cut-Through Relay pipelines."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, RelayV2Session] = {}
        self._consumer_seen: dict[str, datetime] = {}
        self._consumer_paused: dict[str, bool] = {}
        self._fetches: dict[str, RelayV2Fetch] = {}
        self._provider_perf: dict[str, ProviderPerfSample] = {}
        self._provider_endpoints: dict[str, tuple[str, datetime]] = {}

    def update_provider_endpoint(
        self,
        provider_id: str,
        endpoint: str,
        now: Optional[datetime] = None,
    ) -> None:
        pid = str(provider_id or "").strip()
        ep = str(endpoint or "").strip().rstrip("/")
        if not pid or not ep:
            return
        with self._lock:
            self._provider_endpoints[pid] = (ep, now or datetime.utcnow())

    def clear_provider_endpoint(self, provider_id: str) -> None:
        pid = str(provider_id or "").strip()
        if not pid:
            return
        with self._lock:
            self._provider_endpoints.pop(pid, None)

    def get_provider_endpoint(
        self,
        provider_id: str,
        *,
        max_age_seconds: int = 300,
        now: Optional[datetime] = None,
    ) -> Optional[str]:
        pid = str(provider_id or "").strip()
        if not pid:
            return None
        ts = now or datetime.utcnow()
        with self._lock:
            entry = self._provider_endpoints.get(pid)
        if entry is None:
            return None
        ep, updated_at = entry
        if (ts - updated_at).total_seconds() > max(30, int(max_age_seconds)):
            return None
        return ep

    def record_provider_stats(
        self,
        stats: dict[str, dict[str, Any]],
        now: Optional[datetime] = None,
    ) -> None:
        """Merge observed per-provider throughput & failure rates into the rolling EWMA table."""
        if not stats:
            return
        ts = now or datetime.utcnow()
        with self._lock:
            for provider_id, raw in stats.items():
                pid = str(provider_id or "").strip()
                if not pid or not isinstance(raw, dict):
                    continue
                mbps = float(raw.get("mbps") or 0.0)
                ok = max(0, int(raw.get("chunks_ok") or 0))
                failed = max(0, int(raw.get("chunks_failed") or 0))
                total = ok + failed
                if total == 0 and mbps <= 0.0:
                    continue
                fail_obs = (failed / total) if total > 0 else 0.0
                prev = self._provider_perf.get(pid)
                if prev is None or (ts - prev.updated_at).total_seconds() > PROVIDER_PERF_DECAY_SECONDS:
                    init_mbps = mbps if mbps > 0.0 else 5.0
                    self._provider_perf[pid] = ProviderPerfSample(
                        ewma_mbps=init_mbps,
                        ewma_fail_rate=fail_obs,
                        samples=1,
                        updated_at=ts,
                    )
                else:
                    a = PROVIDER_PERF_EWMA_ALPHA
                    if mbps > 0.0:
                        prev.ewma_mbps = (1.0 - a) * prev.ewma_mbps + a * mbps
                    prev.ewma_fail_rate = (1.0 - a) * prev.ewma_fail_rate + a * fail_obs
                    prev.samples += 1
                    prev.updated_at = ts

    def provider_score(
        self,
        provider_id: str,
        static_bw: float,
        now: Optional[datetime] = None,
    ) -> float:
        """Rank score blending measured EWMA throughput (decayed over 30 min) with nominal static_bw."""
        baseline = max(1.0, float(static_bw))
        ts = now or datetime.utcnow()
        with self._lock:
            sample = self._provider_perf.get(provider_id)
        if sample is None:
            return baseline
        age = max(0.0, (ts - sample.updated_at).total_seconds())
        if age >= PROVIDER_PERF_DECAY_SECONDS:
            return baseline
        decay = max(0.0, 1.0 - age / PROVIDER_PERF_DECAY_SECONDS)
        health_factor = max(0.15, 1.0 - min(0.85, sample.ewma_fail_rate))
        measured_score = max(1.0, sample.ewma_mbps * PROVIDER_PERF_SCORE_SCALE * health_factor)
        return decay * measured_score + (1.0 - decay) * baseline

    def provider_weight(
        self,
        provider_id: str,
        now: Optional[datetime] = None,
    ) -> Optional[float]:
        """Measured positive weight for weighted static striping, or None if no fresh observation."""
        ts = now or datetime.utcnow()
        with self._lock:
            sample = self._provider_perf.get(provider_id)
        if sample is None:
            return None
        if max(0.0, (ts - sample.updated_at).total_seconds()) >= PROVIDER_PERF_DECAY_SECONDS:
            return None
        health_factor = max(0.15, 1.0 - min(0.85, sample.ewma_fail_rate))
        return max(1.0, sample.ewma_mbps * health_factor)

    def provider_perf_snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                pid: {
                    "ewma_mbps": round(s.ewma_mbps, 2),
                    "ewma_fail_rate": round(s.ewma_fail_rate, 3),
                    "samples": s.samples,
                    "updated_at": s.updated_at.isoformat() + "Z",
                }
                for pid, s in self._provider_perf.items()
            }

    def note_consumer_poll(
        self,
        consumer_id: str,
        now: Optional[datetime] = None,
        *,
        paused: Optional[bool] = None,
    ) -> None:
        with self._lock:
            self._consumer_seen[consumer_id] = now or datetime.utcnow()
            if paused is not None:
                self._consumer_paused[consumer_id] = bool(paused)

    def consumer_paused(self, consumer_id: str) -> bool:
        with self._lock:
            return bool(self._consumer_paused.get(consumer_id, False))

    def consumer_last_seen(self, consumer_id: str) -> Optional[datetime]:
        with self._lock:
            return self._consumer_seen.get(consumer_id)

    def consumer_online(
        self,
        consumer_id: str,
        *,
        within_seconds: int = RELAY_V2_CONSUMER_STALE_SECONDS,
        now: Optional[datetime] = None,
    ) -> bool:
        with self._lock:
            seen = self._consumer_seen.get(consumer_id)
        if seen is None:
            return False
        return (now or datetime.utcnow()) - seen <= timedelta(seconds=within_seconds)

    def list_sessions(
        self,
        *,
        status_filter: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self.reap_expired()
        cap = max(1, min(int(limit), 500))
        with self._lock:
            rows = sorted(self._sessions.values(), key=lambda s: s.created_at, reverse=True)
            if status_filter:
                wanted = status_filter.strip().lower()
                if wanted == "live":
                    rows = [s for s in rows if s.status in LIVE_RELAY_V2_STATUSES]
                else:
                    rows = [s for s in rows if s.status == wanted]
            out: list[dict[str, Any]] = []
            for s in rows[:cap]:
                payload = s.status_payload()
                payload["uploader_node_id"] = s.uploader_node_id
                payload["provider_ids"] = [p.provider_id for p in s.providers]
                payload["total_chunks"] = s.total_chunks
                payload["chunk_size"] = s.chunk_size
                payload["created_at"] = s.created_at.isoformat() + "Z"
                payload["expires_at"] = s.expires_at.isoformat() + "Z"
                out.append(payload)
            return out

    def active_sessions_by_provider(self) -> dict[str, int]:
        self.reap_expired()
        counts: dict[str, int] = {}
        with self._lock:
            for s in self._sessions.values():
                if s.status not in LIVE_RELAY_V2_STATUSES:
                    continue
                for p in s.providers:
                    counts[p.provider_id] = counts.get(p.provider_id, 0) + 1
        return counts

    def reap_expired(self, now: Optional[datetime] = None) -> int:
        ts = now or datetime.utcnow()
        with self._lock:
            expired = [tid for tid, s in self._sessions.items() if s.expires_at <= ts]
            for tid in expired:
                self._sessions.pop(tid, None)
            return len(expired)

    def create_session(
        self,
        *,
        file_name: str,
        size_bytes: int,
        content_hash: str,
        blake3_hash: Optional[str],
        requested_chunk_size: Optional[int],
        uploader_node_id: Optional[str],
        target_node_id: str,
        target_folder: Optional[str],
        is_micro_bundle: bool,
        providers: list[RelayV2ProviderBinding],
        tail_mirror_ratio: float = 0.10,
        ttl_seconds: int = DEFAULT_RELAY_V2_TTL_SECONDS,
        transfer_id: Optional[str] = None,
        fetch_id: Optional[str] = None,
        dynamic_routing: bool = False,
        provider_weights: Optional[dict[str, float]] = None,
    ) -> RelayV2Session:
        now = datetime.utcnow()
        self.reap_expired(now)
        chunk_size = requested_chunk_size or adaptive_micro_chunk_size(size_bytes)
        chunk_size = max(256 * 1024, min(int(chunk_size), 16 * MIB))
        routes = build_chunk_routes(
            size_bytes=size_bytes,
            chunk_size=chunk_size,
            provider_ids=[p.provider_id for p in providers],
            tail_mirror_ratio=tail_mirror_ratio,
            provider_weights=provider_weights,
        )
        tid = transfer_id or f"r2_{secrets.token_hex(10)}"
        session = RelayV2Session(
            transfer_id=tid,
            file_name=file_name,
            size_bytes=size_bytes,
            content_hash=content_hash,
            blake3_hash=blake3_hash,
            chunk_size=chunk_size,
            total_chunks=len(routes),
            uploader_node_id=uploader_node_id,
            target_node_id=target_node_id,
            target_folder=target_folder,
            is_micro_bundle=is_micro_bundle,
            providers=providers,
            chunk_routes=routes,
            status="streaming",
            created_at=now,
            expires_at=now + timedelta(seconds=max(60, min(ttl_seconds, 86400))),
            fetch_id=fetch_id,
            dynamic_routing=bool(dynamic_routing),
        )
        with self._lock:
            if len(self._sessions) >= MAX_RELAY_V2_SESSIONS:
                # Drop oldest finished sessions first
                finished = [
                    k for k, v in self._sessions.items() if v.status in {"landed", "failed"}
                ]
                for k in finished[:256]:
                    self._sessions.pop(k, None)
            self._sessions[tid] = session
        return session

    def get(self, transfer_id: str) -> Optional[RelayV2Session]:
        self.reap_expired()
        with self._lock:
            return self._sessions.get(transfer_id)

    def find_live_session(self, content_hash: str, target_node_id: str) -> Optional[RelayV2Session]:
        """The newest non-terminal session already delivering this content to this target."""
        self.reap_expired()
        with self._lock:
            live = [
                s
                for s in self._sessions.values()
                if s.content_hash == content_hash
                and s.target_node_id == target_node_id
                and s.status in LIVE_RELAY_V2_STATUSES
            ]
        return max(live, key=lambda s: s.created_at) if live else None

    def add_watcher(self, transfer_id: str, node_id: Optional[str]) -> None:
        if not node_id:
            return
        with self._lock:
            sess = self._sessions.get(transfer_id)
            if sess is not None:
                sess.watchers.add(node_id)

    def claim_pending_for_consumer(
        self,
        consumer_id: str,
        worker_id: str,
        *,
        limit: int = 4,
        lease_seconds: int = DEFAULT_RELAY_V2_LEASE_SECONDS,
    ) -> list[RelayV2Session]:
        now = datetime.utcnow()
        self.reap_expired(now)
        stale_cutoff = now - timedelta(seconds=max(15, lease_seconds))
        claimed: list[RelayV2Session] = []
        with self._lock:
            candidates = sorted(
                self._sessions.values(),
                key=lambda s: (not s.is_micro_bundle, s.size_bytes, s.created_at),
            )
            cap = max(1, min(int(limit), 1000))
            for sess in candidates:
                if len(claimed) >= cap:
                    break
                if sess.target_node_id != consumer_id:
                    continue
                if sess.status == "streaming":
                    sess.status = "claimed"
                    sess.claimed_by = worker_id
                    sess.claimed_at = now
                    claimed.append(sess)
                elif (
                    sess.status == "claimed"
                    and sess.claimed_at is not None
                    and sess.claimed_at <= stale_cutoff
                ):
                    sess.claimed_by = worker_id
                    sess.claimed_at = now
                    claimed.append(sess)
        return claimed

    def complete_session(
        self,
        transfer_id: str,
        *,
        success: bool,
        landed_path: Optional[str] = None,
        unpacked_files: Optional[list[str]] = None,
        bytes_transferred: int = 0,
        duration_ms: int = 0,
        avg_mbps: float = 0.0,
        error: Optional[str] = None,
    ) -> Optional[RelayV2Session]:
        with self._lock:
            sess = self._sessions.get(transfer_id)
            if sess is None:
                return None
            if sess.status in TERMINAL_RELAY_V2_STATUSES:
                # Retried completion reports must not flip a landed session to failed
                # (or re-land a failed one); the first terminal report wins.
                return sess
            sess.status = "landed" if success else "failed"
            sess.landed_path = landed_path
            sess.unpacked_files = list(unpacked_files or [])
            sess.bytes_transferred = int(bytes_transferred or 0)
            sess.duration_ms = int(duration_ms or 0)
            sess.avg_mbps = float(avg_mbps or 0.0)
            sess.error = error
            if not success and sess.fetch_id:
                f = self._fetches.get(sess.fetch_id)
                err_low = str(error or "").lower()
                transient_relay_loss = any(
                    tok in err_low
                    for tok in ("incomplete after uploader finished", "stalled", "not_found")
                )
                if (
                    f is not None
                    and f.status == "sending"
                    and f.transfer_id == transfer_id
                    and transient_relay_loss
                    and f.attempts < f.max_attempts
                ):
                    f.attempts += 1
                    f.status = "queued"
                    f.transfer_id = None
                    f.claimed_at = None
                    f.last_heartbeat_at = None
                    f.created_at = datetime.utcnow()
                    f.error = None
            return sess

    # -- fetch: a storage device pushes a landed file to the requesting device -------------

    def _reap_fetches(self, now: datetime) -> None:
        with self._lock:
            for fid, f in list(self._fetches.items()):
                if f.status == "queued" and now - f.created_at > timedelta(seconds=RELAY_V2_FETCH_CLAIM_SECONDS):
                    self._finish_fetch(f, "failed", "source_not_responding", now)
                elif f.status == "claimed" and f.claimed_at is not None:
                    last_alive = (
                        f.last_heartbeat_at
                        if f.last_heartbeat_at is not None and f.last_heartbeat_at > f.claimed_at
                        else f.claimed_at
                    )
                    if now - last_alive > timedelta(seconds=RELAY_V2_FETCH_START_SECONDS):
                        self._finish_fetch(f, "failed", "source_did_not_start", now)
                if f.finished_at is not None and now - f.finished_at > timedelta(seconds=RELAY_V2_FETCH_RETAIN_SECONDS):
                    self._fetches.pop(fid, None)

    @staticmethod
    def _finish_fetch(f: RelayV2Fetch, status: str, error: Optional[str], now: datetime) -> None:
        if f.status in TERMINAL_RELAY_V2_STATUSES:
            return
        f.status = status
        f.error = error
        f.finished_at = now

    def create_fetch(
        self,
        *,
        requester_node_id: str,
        source_node_id: str,
        content_hash: str = "",
        size_bytes: int = 0,
        file_name: str,
        source_path: str,
        target_folder: Optional[str] = None,
        initiated_by: Optional[str] = None,
        allowed_pull_prefixes: Optional[list[str]] = None,
    ) -> RelayV2Fetch:
        now = datetime.utcnow()
        self._reap_fetches(now)
        fetch = RelayV2Fetch(
            fetch_id=f"f2_{secrets.token_hex(10)}",
            requester_node_id=requester_node_id,
            source_node_id=source_node_id,
            content_hash=content_hash,
            size_bytes=max(0, int(size_bytes)),
            file_name=file_name,
            source_path=source_path,
            target_folder=target_folder,
            initiated_by=initiated_by,
            allowed_pull_prefixes=list(allowed_pull_prefixes) if allowed_pull_prefixes is not None else None,
            created_at=now,
        )
        with self._lock:
            if len(self._fetches) >= MAX_RELAY_V2_FETCHES:
                for k in [k for k, v in self._fetches.items() if v.finished_at is not None][:128]:
                    self._fetches.pop(k, None)
            self._fetches[fetch.fetch_id] = fetch
        return fetch

    def update_fetch_metadata(
        self,
        fetch_id: str,
        *,
        size_bytes: Optional[int] = None,
        content_hash: Optional[str] = None,
        file_name: Optional[str] = None,
    ) -> Optional[RelayV2Fetch]:
        with self._lock:
            f = self._fetches.get(fetch_id)
            if f is None:
                return None
            if size_bytes is not None and size_bytes > 0:
                f.size_bytes = int(size_bytes)
            if content_hash:
                f.content_hash = content_hash
            if file_name:
                f.file_name = file_name
            return f

    def list_fetches(
        self,
        *,
        node_id: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self._reap_fetches(datetime.utcnow())
        cap = max(1, min(int(limit), 500))
        with self._lock:
            rows = sorted(self._fetches.values(), key=lambda f: f.created_at, reverse=True)
            if node_id:
                rows = [f for f in rows if node_id in {f.source_node_id, f.requester_node_id}]
            ids = [f.fetch_id for f in rows[:cap]]
        return [p for fid in ids if (p := self.fetch_status_payload(fid)) is not None]

    def get_fetch(self, fetch_id: str) -> Optional[RelayV2Fetch]:
        self._reap_fetches(datetime.utcnow())
        with self._lock:
            return self._fetches.get(fetch_id)

    def claim_fetches_for_source(self, source_node_id: str, *, limit: int = 2) -> list[RelayV2Fetch]:
        now = datetime.utcnow()
        self._reap_fetches(now)
        claimed: list[RelayV2Fetch] = []
        with self._lock:
            cap = max(1, min(int(limit), 1000))
            for f in sorted(self._fetches.values(), key=lambda f: f.created_at):
                if len(claimed) >= cap:
                    break
                if f.source_node_id == source_node_id and f.status == "queued":
                    f.status = "claimed"
                    f.claimed_at = now
                    claimed.append(f)
        return claimed

    def heartbeat_fetch(self, fetch_id: str, now: Optional[datetime] = None) -> Optional[RelayV2Fetch]:
        """Refresh liveness for a claimed transfer while the source client hashes a large file."""
        ts = now or datetime.utcnow()
        with self._lock:
            f = self._fetches.get(fetch_id)
            if f is None:
                return None
            if f.status == "claimed":
                f.last_heartbeat_at = ts
            return f

    def start_fetch(self, fetch_id: str, transfer_id: str) -> None:
        with self._lock:
            f = self._fetches.get(fetch_id)
            if f is not None and f.status == "claimed":
                f.status = "sending"
                f.transfer_id = transfer_id

    def fail_fetch(self, fetch_id: str, error: str) -> Optional[RelayV2Fetch]:
        with self._lock:
            f = self._fetches.get(fetch_id)
            if f is not None:
                self._finish_fetch(f, "failed", error, datetime.utcnow())
            return f

    def fetch_status_payload(self, fetch_id: str) -> Optional[dict[str, Any]]:
        """Fetch state merged with its relay session; never exposes the source's storage path."""
        now = datetime.utcnow()
        self.reap_expired(now)
        self._reap_fetches(now)
        with self._lock:
            f = self._fetches.get(fetch_id)
            if f is None:
                return None
            sess = self._sessions.get(f.transfer_id) if f.transfer_id else None
            if f.status == "sending":
                if sess is None:
                    self._finish_fetch(f, "failed", "relay session expired before landing", now)
                elif sess.status in TERMINAL_RELAY_V2_STATUSES:
                    self._finish_fetch(f, sess.status, sess.error, now)
            return {
                "fetch_id": f.fetch_id,
                "transfer_job_id": f.fetch_id,
                "status": f.status,
                "content_hash": f.content_hash,
                "size_bytes": f.size_bytes,
                "file_name": f.file_name,
                "source_node_id": f.source_node_id,
                "requester_node_id": f.requester_node_id,
                "target_node_id": f.requester_node_id,
                "target_folder": f.target_folder,
                "initiated_by": f.initiated_by,
                "transfer_id": f.transfer_id,
                "bytes_transferred": sess.bytes_transferred if sess else 0,
                "avg_mbps": sess.avg_mbps if sess else 0.0,
                "error": f.error,
                "created_at": f.created_at.isoformat() + "Z",
            }

    def record_ready_chunks(
        self,
        transfer_id: str,
        chunks: list[tuple[int, str]],
        *,
        uploader_done: bool = False,
        provider_stats: Optional[dict[str, dict[str, Any]]] = None,
    ) -> Optional[dict[str, Any]]:
        """Idempotently record chunks pushed into provider RAM during a dynamic-routing session."""
        if provider_stats:
            self.record_provider_stats(provider_stats)
        with self._lock:
            sess = self._sessions.get(transfer_id)
            if sess is None:
                return None
            valid_providers = {p.provider_id for p in sess.providers}
            for chunk_index, provider_id in chunks:
                idx = int(chunk_index)
                pid = str(provider_id or "").strip()
                if idx < 0 or idx >= sess.total_chunks or pid not in valid_providers:
                    continue
                key = (idx, pid)
                if key not in sess.ready_set:
                    sess.ready_set.add(key)
                    sess.ready_chunks.append({"chunk_index": idx, "provider_id": pid})
            if uploader_done:
                sess.uploader_done = True
            return {
                "transfer_id": sess.transfer_id,
                "ready_count": len(sess.ready_chunks),
                "uploader_done": sess.uploader_done,
                "acked_chunks": sorted(sess.acked_chunks),
            }

    def record_acked_chunks(
        self,
        transfer_id: str,
        chunk_indices: list[int],
    ) -> Optional[dict[str, Any]]:
        """Record chunks confirmed downloaded & staged by the receiving client."""
        with self._lock:
            sess = self._sessions.get(transfer_id)
            if sess is None:
                return None
            for raw in chunk_indices:
                idx = int(raw)
                if 0 <= idx < sess.total_chunks:
                    sess.acked_chunks.add(idx)
            return {
                "transfer_id": sess.transfer_id,
                "acked_count": len(sess.acked_chunks),
            }

    def get_ready_chunks(self, transfer_id: str, *, after: int = 0) -> Optional[dict[str, Any]]:
        """Return ready (chunk_index, provider_id) entries appended after cursor `after`."""
        with self._lock:
            sess = self._sessions.get(transfer_id)
            if sess is None:
                return None
            start = max(0, int(after))
            sliced = list(sess.ready_chunks[start:])
            return {
                "transfer_id": sess.transfer_id,
                "status": sess.status,
                "cursor": len(sess.ready_chunks),
                "uploader_done": sess.uploader_done,
                "chunks": sliced,
            }

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._consumer_seen.clear()
            self._consumer_paused.clear()
            self._fetches.clear()
            self._provider_perf.clear()
            self._provider_endpoints.clear()


class RelayRuntimePolicy:
    """Global runtime concurrency & rate defaults for relay-v2 orchestration (persisted via events)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._overrides: dict[str, Any] = {}
        self._hydrated: bool = False

    def is_hydrated(self) -> bool:
        with self._lock:
            return self._hydrated

    def mark_hydrated(self) -> None:
        with self._lock:
            self._hydrated = True

    def hydrate_from_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Restore persisted explicit policy overrides loaded from the control-plane database."""
        with self._lock:
            self._hydrated = True
            if self._overrides:
                # In-process updates already happened before hydration completed; keep newer values.
                return self._snapshot_unlocked()
            # Prefer explicit `"overrides"` map so un-overridden fields continue to follow env defaults.
            source = payload.get("overrides") if isinstance(payload.get("overrides"), dict) else payload
            if isinstance(source.get("default_provider_parallelism_cap"), (int, float)):
                self._overrides["default_provider_parallelism_cap"] = max(
                    1, min(16, int(source["default_provider_parallelism_cap"]))
                )
            if isinstance(source.get("default_max_providers"), (int, float)):
                self._overrides["default_max_providers"] = max(
                    1, min(32, int(source["default_max_providers"]))
                )
            if isinstance(source.get("default_tail_mirror_ratio"), (int, float)):
                self._overrides["default_tail_mirror_ratio"] = max(
                    0.0, min(0.25, float(source["default_tail_mirror_ratio"]))
                )
            gl = source.get("global_rate_limit_mbps")
            if isinstance(gl, (int, float)) and float(gl) > 0:
                self._overrides["global_rate_limit_mbps"] = max(1.0, float(gl))
            return self._snapshot_unlocked()

    def overrides_snapshot(self) -> dict[str, Any]:
        """Return only explicitly overridden policy fields (excludes env-var defaults)."""
        with self._lock:
            return dict(self._overrides)

    def _snapshot_unlocked(self) -> dict[str, Any]:
        ov = self._overrides
        env_par = max(1, min(16, int(os.getenv("CP_RELAY_V2_PROVIDER_PARALLELISM", "4") or 4)))
        env_max_prov = max(1, min(32, int(os.getenv("CP_RELAY_V2_MAX_PROVIDERS", "8") or 8)))
        return {
            "default_provider_parallelism_cap": int(ov.get("default_provider_parallelism_cap", env_par)),
            "default_max_providers": int(ov.get("default_max_providers", env_max_prov)),
            "default_tail_mirror_ratio": float(ov.get("default_tail_mirror_ratio", 0.10)),
            "global_rate_limit_mbps": ov.get("global_rate_limit_mbps"),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def update(
        self,
        *,
        default_provider_parallelism_cap: Optional[int] = None,
        default_max_providers: Optional[int] = None,
        default_tail_mirror_ratio: Optional[float] = None,
        global_rate_limit_mbps: Optional[float] = None,
        clear_global_rate_limit: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            self._hydrated = True
            if default_provider_parallelism_cap is not None:
                self._overrides["default_provider_parallelism_cap"] = max(
                    1, min(16, int(default_provider_parallelism_cap))
                )
            if default_max_providers is not None:
                self._overrides["default_max_providers"] = max(
                    1, min(32, int(default_max_providers))
                )
            if default_tail_mirror_ratio is not None:
                self._overrides["default_tail_mirror_ratio"] = max(
                    0.0, min(0.25, float(default_tail_mirror_ratio))
                )
            if clear_global_rate_limit:
                self._overrides.pop("global_rate_limit_mbps", None)
            elif global_rate_limit_mbps is not None:
                self._overrides["global_rate_limit_mbps"] = max(1.0, float(global_rate_limit_mbps))
            return self._snapshot_unlocked()

    def clear(self) -> None:
        with self._lock:
            self._overrides.clear()
            self._hydrated = False


async def ensure_relay_policy_hydrated(session) -> dict[str, Any]:
    """Lazily restore the last persisted global relay policy from `events` on cold start."""
    if relay_v2_policy.is_hydrated():
        return relay_v2_policy.snapshot()
    try:
        import json as _json
        from sqlalchemy import select as _select
        from app.core.enums import EventType as _EventType
        from app.models.event import EventORM as _EventORM

        row = (
            await session.execute(
                _select(_EventORM)
                .where(
                    _EventORM.event_type == _EventType.RELAY_POLICY_UPDATED.value,
                    _EventORM.target == "global",
                )
                .order_by(_EventORM.created_at.desc(), _EventORM.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None and row.payload_json:
            parsed = _json.loads(row.payload_json)
            if isinstance(parsed, dict):
                return relay_v2_policy.hydrate_from_payload(parsed)
    except Exception as exc:
        logger.warning(
            "Failed to hydrate persisted global relay policy from database; will retry on next request: %s",
            exc,
        )
        return relay_v2_policy.snapshot()
    relay_v2_policy.mark_hydrated()
    return relay_v2_policy.snapshot()


relay_v2_store = RelayV2SessionStore()
relay_v2_probe_cache = ProviderProbeCache()
relay_v2_policy = RelayRuntimePolicy()
# Serializes init for one (content, target) so concurrent duplicates find the first session.
relay_v2_init_locks = KeyedAsyncLocks()
