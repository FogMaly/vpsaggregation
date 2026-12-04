"""Consumer worker that leases and executes control-plane transfer plans."""
from __future__ import annotations

import argparse
import collections
import hashlib
import http.client
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.agent.consumer_downloader import (
    DownloadError,
    download_from_plan,
    post_report,
    report_url_for_plan,
    token_for_provider,
)
from app.agent.data_endpoint_policy import is_safe_control_endpoint


DEFAULT_LEASE_SECONDS = 60
MAX_TOKEN_REFRESH_INTERVAL_SECONDS = 20.0
MAX_CLAIM_REFRESH_ATTEMPTS = 3
CLAIM_REFRESH_RETRY_BASE_SECONDS = 0.25
# A LocalAPI ts-dial may consume up to 30 seconds before the Provider request
# is written.  Keep enough capability lifetime for that dial plus one adaptive
# range segment and scheduling jitter; otherwise a token that looked healthy
# before a cold DERP connection can be expired when it reaches the Provider.
MIN_TOKEN_VALIDITY_SECONDS = 45.0
# Direct HTTPS providers have no 30s DERP dial latency; keeping an 18s buffer
# avoids hammering POST /claim every 15s on 60s transfer tokens.
MIN_HTTPS_TOKEN_VALIDITY_SECONDS = 18.0
CONTROL_KEEPALIVE_IDLE_SECONDS = 25.0
CONTROL_KEEPALIVE_MAX_IDLE = 8
MAX_WORKER_ID_LENGTH = 128
MAX_CONTROL_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_CONTROL_ERROR_BYTES = 64 * 1024
CONTROL_USER_AGENT = "VPSAggregation-DataPlane/0.2.0"


class WorkerError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_CONTROL_SSL_LOCK = threading.Lock()
_CONTROL_SSL_CACHE: dict[str, ssl.SSLContext] = {}
_CONTROL_STALE_ERRORS = (
    http.client.BadStatusLine,
    http.client.RemoteDisconnected,
    http.client.CannotSendRequest,
    ConnectionError,
    ssl.SSLEOFError,
    ssl.SSLZeroReturnError,
)


def _control_ssl_context(effective_ca: Optional[str]) -> ssl.SSLContext:
    key = effective_ca or ""
    with _CONTROL_SSL_LOCK:
        cached = _CONTROL_SSL_CACHE.get(key)
        if cached is not None:
            return cached
    context = ssl.create_default_context(cafile=effective_ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    with _CONTROL_SSL_LOCK:
        if len(_CONTROL_SSL_CACHE) >= 16:
            _CONTROL_SSL_CACHE.clear()
        _CONTROL_SSL_CACHE[key] = context
    return context


class _ControlConnectionPool:
    """Thread-safe HTTP/1.1 Keep-Alive connection pool for control-plane JSON calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, str, int, str], collections.deque[tuple[http.client.HTTPConnection, float]]] = {}

    def checkout(self, key: tuple[str, str, int, str]) -> Optional[http.client.HTTPConnection]:
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        chosen: Optional[http.client.HTTPConnection] = None
        with self._lock:
            bucket = self._idle.get(key)
            if bucket:
                while bucket:
                    conn, stored_at = bucket.pop()
                    if now - stored_at <= CONTROL_KEEPALIVE_IDLE_SECONDS and conn.sock is not None:
                        chosen = conn
                        break
                    stale.append(conn)
                if not bucket:
                    self._idle.pop(key, None)
        for conn in stale:
            try:
                conn.close()
            except OSError:
                pass
        return chosen

    def release(self, key: tuple[str, str, int, str], conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            try:
                conn.close()
            except OSError:
                pass
            return
        now = time.monotonic()
        evicted: Optional[http.client.HTTPConnection] = None
        with self._lock:
            bucket = self._idle.setdefault(key, collections.deque())
            if len(bucket) >= CONTROL_KEEPALIVE_MAX_IDLE:
                evicted, _ = bucket.popleft()
            bucket.append((conn, now))
        if evicted is not None:
            try:
                evicted.close()
            except OSError:
                pass


_control_connection_pool = _ControlConnectionPool()


def _open_control_request(
    request: urllib.request.Request,
    *,
    timeout: int,
    ca_file: Optional[str] = None,
):
    effective_ca = (
        (ca_file or "").strip()
        or os.environ.get("VPSAGG_CONTROL_CA_FILE", "").strip()
        or None
    )
    handlers: list[Any] = [urllib.request.ProxyHandler({}), _RejectRedirects()]
    if effective_ca is not None:
        handlers.insert(1, urllib.request.HTTPSHandler(context=_control_ssl_context(effective_ca)))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(request, timeout=timeout)


def _pooled_control_json_request(
    method: str,
    url: str,
    body: Optional[bytes],
    headers: dict[str, str],
    *,
    timeout: int,
    ca_file: Optional[str] = None,
) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if scheme not in {"http", "https"} or not host:
        raise WorkerError("control-plane endpoint URL is invalid")
    port = parsed.port or (443 if scheme == "https" else 80)
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    effective_ca = (
        (ca_file or "").strip()
        or os.environ.get("VPSAGG_CONTROL_CA_FILE", "").strip()
        or None
    )
    pool_key = (scheme, host.lower(), port, effective_ca or "")
    req_headers = {**headers, "Connection": "keep-alive"}
    conn = _control_connection_pool.checkout(pool_key)
    reused = conn is not None
    while True:
        if conn is None:
            if scheme == "https":
                conn = http.client.HTTPSConnection(
                    host,
                    port,
                    timeout=timeout,
                    context=_control_ssl_context(effective_ca),
                )
            else:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            conn.request(method, target, body=body, headers=req_headers)
            response = conn.getresponse()
        except _CONTROL_STALE_ERRORS:
            try:
                conn.close()
            except OSError:
                pass
            if not reused:
                raise WorkerError(f"control-plane {method} request failed") from None
            conn, reused = None, False
            continue
        except (OSError, http.client.HTTPException):
            try:
                conn.close()
            except OSError:
                pass
            raise WorkerError(f"control-plane {method} request failed") from None
        break

    status = int(response.status)
    reusable = not response.will_close
    try:
        if 300 <= status < 400:
            response.read(MAX_CONTROL_ERROR_BYTES)
            raise WorkerError(f"control-plane {method} failed: HTTP {status}", status_code=status)
        if status >= 400:
            response.read(MAX_CONTROL_ERROR_BYTES)
            raise WorkerError(f"control-plane {method} failed: HTTP {status}", status_code=status)
        payload = response.read(MAX_CONTROL_RESPONSE_BYTES + 1)
        if len(payload) > MAX_CONTROL_RESPONSE_BYTES:
            reusable = False
            raise WorkerError("control plane returned an oversized response")
    except WorkerError:
        if reusable and response.isclosed():
            _control_connection_pool.release(pool_key, conn)
        else:
            try:
                conn.close()
            except OSError:
                pass
        raise
    except (OSError, http.client.HTTPException):
        try:
            conn.close()
        except OSError:
            pass
        raise WorkerError(f"control-plane {method} request failed") from None

    if reusable and response.isclosed():
        _control_connection_pool.release(pool_key, conn)
    else:
        try:
            conn.close()
        except OSError:
            pass
    return payload


def _worker_id(consumer_id: str, explicit: Optional[str] = None) -> str:
    if explicit is not None:
        value = explicit.strip()
        if not value or len(value) > MAX_WORKER_ID_LENGTH:
            raise WorkerError("worker_id must contain 1-128 non-whitespace characters")
        return value
    raw = f"{consumer_id}:{socket.gethostname()}:{os.getpid()}"
    if len(raw) <= MAX_WORKER_ID_LENGTH:
        return raw
    suffix = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"{raw[: MAX_WORKER_ID_LENGTH - len(suffix) - 1]}:{suffix}"


def _api_base(control_url: str) -> str:
    base = control_url.rstrip("/")
    return base if urllib.parse.urlparse(base).path.rstrip("/").endswith("/api") else f"{base}/api"


def request_json(
    method: str,
    url: str,
    payload: Optional[dict[str, Any]] = None,
    api_key: Optional[str] = None,
    timeout: int = 20,
    *,
    node_token: Optional[str] = None,
    ca_file: Optional[str] = None,
) -> Any:
    if not is_safe_control_endpoint(url):
        raise WorkerError("control-plane requests require HTTPS outside loopback")
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "User-Agent": CONTROL_USER_AGENT,
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if node_token:
        headers["X-Node-Token"] = node_token
    elif api_key:
        headers["X-API-Key"] = api_key
    response_body = _pooled_control_json_request(
        method,
        url,
        body,
        headers,
        timeout=timeout,
        ca_file=ca_file,
    )
    if not response_body:
        return None
    try:
        return json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkerError("control plane returned invalid JSON") from exc


def list_active_plans(
    control_url: str,
    consumer_id: str,
    api_key: Optional[str] = None,
    limit: int = 10,
    timeout: int = 20,
    *,
    node_token: Optional[str] = None,
    worker_id: Optional[str] = None,
    ca_file: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Compatibility name; only plans whose lease can be claimed are returned."""
    query_values = {"consumer_id": consumer_id, "status": "claimable", "limit": limit}
    if worker_id:
        query_values["worker_id"] = worker_id
    query = urllib.parse.urlencode(query_values)
    url = f"{_api_base(control_url)}/transfers/plans?{query}"
    req_kwargs: dict[str, Any] = {"ca_file": ca_file} if ca_file else {}
    payload = request_json(
        "GET",
        url,
        api_key=api_key,
        node_token=node_token,
        timeout=timeout,
        **req_kwargs,
    )
    if not isinstance(payload, list):
        raise WorkerError("control plane did not return a plan list")
    return payload


def claim_plan(
    control_url: str,
    plan_id: str,
    worker_id: str,
    *,
    node_token: Optional[str] = None,
    api_key: Optional[str] = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    timeout: int = 20,
    ca_file: Optional[str] = None,
) -> dict[str, Any]:
    encoded_plan_id = urllib.parse.quote(plan_id, safe="")
    req_kwargs: dict[str, Any] = {"ca_file": ca_file} if ca_file else {}
    payload = request_json(
        "POST",
        f"{_api_base(control_url)}/transfers/plans/{encoded_plan_id}/claim",
        {"worker_id": worker_id, "lease_seconds": lease_seconds},
        api_key=api_key,
        node_token=node_token,
        timeout=timeout,
        **req_kwargs,
    )
    if not isinstance(payload, dict) or payload.get("plan_id") != plan_id:
        raise WorkerError("control plane returned an invalid claimed plan")
    if payload.get("claimed_by") != worker_id or payload.get("status") != "running":
        raise WorkerError("control plane did not return a running lease owned by this worker")
    return payload


def get_plan(
    control_url: str,
    plan_id: str,
    *,
    node_token: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: int = 20,
    ca_file: Optional[str] = None,
) -> dict[str, Any]:
    encoded_plan_id = urllib.parse.quote(plan_id, safe="")
    req_kwargs: dict[str, Any] = {"ca_file": ca_file} if ca_file else {}
    payload = request_json(
        "GET",
        f"{_api_base(control_url)}/transfers/plans/{encoded_plan_id}",
        api_key=api_key,
        node_token=node_token,
        timeout=timeout,
        **req_kwargs,
    )
    if not isinstance(payload, dict) or payload.get("plan_id") != plan_id:
        raise WorkerError("control plane returned an invalid plan status")
    return payload


def update_chunk_progress(
    control_url: str,
    plan_id: str,
    chunk_id: str,
    *,
    worker_id: str,
    bytes_completed: int,
    status: str,
    attempt_scope: str,
    attempt_id: str,
    provider_id: str,
    node_token: Optional[str] = None,
    api_key: Optional[str] = None,
    error_code: Optional[str] = None,
    error_message: Optional[str] = None,
    endpoint_candidate_index: Optional[int] = None,
    resumed: bool = False,
    timeout: int = 20,
    ca_file: Optional[str] = None,
) -> dict[str, Any]:
    plan_path = urllib.parse.quote(plan_id, safe="")
    chunk_path = urllib.parse.quote(chunk_id, safe="")
    payload = {
        "worker_id": worker_id,
        "bytes_completed": bytes_completed,
        "status": status,
        "attempt_scope": attempt_scope,
        "attempt_id": attempt_id,
        "provider_id": provider_id,
        "endpoint_candidate_index": endpoint_candidate_index,
        "resumed": resumed,
        "error_code": error_code,
        "error_message": error_message,
    }
    req_kwargs: dict[str, Any] = {"ca_file": ca_file} if ca_file else {}
    response = request_json(
        "PUT",
        f"{_api_base(control_url)}/transfers/plans/{plan_path}/chunks/{chunk_path}/progress",
        payload,
        api_key=api_key,
        node_token=node_token,
        timeout=timeout,
        **req_kwargs,
    )
    if not isinstance(response, dict):
        raise WorkerError("control plane returned invalid chunk progress")
    return response


class _Lease:
    """Refresh a lease and replace expiring provider tokens while I/O is active."""

    def __init__(
        self,
        plan: dict[str, Any],
        *,
        control_url: str,
        worker_id: str,
        node_token: Optional[str],
        api_key: Optional[str],
        lease_seconds: int,
        timeout: int,
        control_ca_file: Optional[str] = None,
    ) -> None:
        self._plan = dict(plan)
        self.control_url = control_url
        self.worker_id = worker_id
        self.node_token = node_token
        self.api_key = api_key
        self.lease_seconds = lease_seconds
        self.timeout = timeout
        self.control_ca_file = control_ca_file
        self.refresh_interval = min(
            max(5.0, lease_seconds / 2),
            MAX_TOKEN_REFRESH_INTERVAL_SECONDS,
        )
        self.status_poll_interval = min(2.0, max(0.5, lease_seconds / 10))
        self.last_refresh = time.monotonic()
        self.last_error: Optional[WorkerError] = None
        self.interrupted_status: Optional[str] = None
        self._plan_lock = threading.RLock()
        self._claim_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def plan(self) -> dict[str, Any]:
        with self._plan_lock:
            return dict(self._plan)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="vpsagg-lease", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=max(self.timeout + 1, 2))

    def _run(self) -> None:
        while not self._stop.wait(self.status_poll_interval):
            try:
                self.probe()
                self.refresh(force=False)
            except WorkerError as exc:
                self.last_error = exc
                if self.interrupted_status or exc.status_code in {401, 403, 404, 409}:
                    return

    def probe(self) -> dict[str, Any]:
        current = self.plan
        ca_kwargs: dict[str, Any] = (
            {"ca_file": self.control_ca_file} if self.control_ca_file else {}
        )
        observed = get_plan(
            self.control_url,
            str(current["plan_id"]),
            node_token=self.node_token,
            api_key=self.api_key,
            timeout=self.timeout,
            **ca_kwargs,
        )
        status = str(observed.get("status") or "")
        owner = observed.get("claimed_by")
        if status != "running" or owner != self.worker_id:
            self.interrupted_status = (
                status if status and status != "running" else "reassigned"
            )
            error = WorkerError(
                f"download plan is {self.interrupted_status}",
                status_code=409,
            )
            self.last_error = error
            raise error
        with self._plan_lock:
            self._plan = dict(observed)
        return dict(observed)

    def refresh(self, *, force: bool = True) -> dict[str, Any]:
        with self._claim_lock:
            age = time.monotonic() - self.last_refresh
            if not force and age < self.refresh_interval:
                return self.plan
            current = self.plan
            return self._claim_with_transient_retries_locked(current)

    @staticmethod
    def _retryable_claim_error(exc: WorkerError) -> bool:
        status = exc.status_code
        return status is None or status in {408, 425, 429} or status >= 500

    def _claim_with_transient_retries_locked(
        self,
        current: dict[str, Any],
    ) -> dict[str, Any]:
        """Renew a lease across bounded, non-authoritative control failures.

        A claim can lose a PostgreSQL deadlock race or encounter a short
        gateway/network failure even though the existing lease and identity
        binding remain valid.  Authorization and plan-state responses are
        authoritative and are never retried here.
        """
        for attempt in range(MAX_CLAIM_REFRESH_ATTEMPTS):
            try:
                return self._claim_current_locked(current)
            except WorkerError as exc:
                if (
                    not self._retryable_claim_error(exc)
                    or attempt + 1 >= MAX_CLAIM_REFRESH_ATTEMPTS
                ):
                    raise
                delay = CLAIM_REFRESH_RETRY_BASE_SECONDS * (2**attempt)
                if self._stop.wait(delay):
                    raise
                # Another caller cannot rotate the shared plan while this
                # method owns _claim_lock, but re-read it to keep the helper
                # correct if that locking contract changes later.
                current = self.plan
        raise AssertionError("unreachable claim refresh retry state")

    def _claim_current_locked(self, current: dict[str, Any]) -> dict[str, Any]:
        """Renew a plan while the caller holds ``_claim_lock``."""
        ca_kwargs: dict[str, Any] = (
            {"ca_file": self.control_ca_file} if self.control_ca_file else {}
        )
        try:
            refreshed = claim_plan(
                self.control_url,
                str(current["plan_id"]),
                self.worker_id,
                node_token=self.node_token,
                api_key=self.api_key,
                lease_seconds=self.lease_seconds,
                timeout=self.timeout,
                **ca_kwargs,
            )
        except WorkerError as exc:
            self.last_error = exc
            if exc.status_code in {401, 403, 404, 409}:
                self.interrupted_status = self.interrupted_status or "unavailable"
            raise
        with self._plan_lock:
            self._plan = dict(refreshed)
        self.last_refresh = time.monotonic()
        self.last_error = None
        return dict(refreshed)

    @staticmethod
    def _token_seconds_remaining(
        plan: dict[str, Any],
        provider_id: str,
    ) -> Optional[float]:
        raw = plan.get("auth_tokens")
        if raw is None:
            raw = plan.get("auth_tokens_json")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return 0.0
        if not isinstance(raw, dict):
            return None
        entry = raw.get(provider_id)
        if not isinstance(entry, dict) or not entry.get("token"):
            return None
        expires_at = entry.get("expires_at")
        if not isinstance(expires_at, str) or not expires_at:
            return None
        try:
            parsed = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            return 0.0
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp() - time.time()

    @staticmethod
    def _min_token_validity_seconds(plan: dict[str, Any], provider_id: str) -> float:
        raw_providers = plan.get("providers")
        if raw_providers is None:
            raw_providers = plan.get("providers_json")
        if isinstance(raw_providers, str):
            try:
                raw_providers = json.loads(raw_providers)
            except json.JSONDecodeError:
                return MIN_TOKEN_VALIDITY_SECONDS
        if isinstance(raw_providers, list):
            for entry in raw_providers:
                if not isinstance(entry, dict) or str(entry.get("provider_id") or "") != provider_id:
                    continue
                candidates = entry.get("endpoint_candidates")
                if isinstance(candidates, list) and candidates:
                    modes = {
                        str(c.get("transport_mode") or "").strip().lower()
                        for c in candidates
                        if isinstance(c, dict)
                    }
                    if modes and modes == {"https"}:
                        return MIN_HTTPS_TOKEN_VALIDITY_SECONDS
        return MIN_TOKEN_VALIDITY_SECONDS

    def _refresh_expiring_token(self, provider_id: str) -> None:
        with self._claim_lock:
            current = self.plan
            remaining = self._token_seconds_remaining(current, provider_id)
            min_validity = self._min_token_validity_seconds(current, provider_id)
            # A concurrent range may already have renewed the shared plan while
            # this thread was waiting for the lock.
            if remaining is None or remaining > min_validity:
                return
            self._claim_with_transient_retries_locked(current)

    def ensure_current(self) -> None:
        if self.interrupted_status and self.last_error:
            raise self.last_error
        age = time.monotonic() - self.last_refresh
        if age >= self.refresh_interval:
            self.refresh(force=False)
        if self.last_error and (
            self.last_error.status_code in {401, 403, 404, 409}
            or age >= self.lease_seconds * 0.9
        ):
            raise self.last_error

    def token(self, provider_id: str) -> Optional[str]:
        self.ensure_current()
        with self._plan_lock:
            current = dict(self._plan)
        remaining = self._token_seconds_remaining(current, provider_id)
        min_validity = self._min_token_validity_seconds(current, provider_id)
        if remaining is not None and remaining <= min_validity:
            self._refresh_expiring_token(provider_id)
        with self._plan_lock:
            return token_for_provider(self._plan, provider_id)


def _failure_report(
    plan: dict[str, Any],
    exc: BaseException,
    duration_ms: int,
    *,
    providers_failed: set[str],
) -> dict[str, Any]:
    return {
        "plan_id": plan.get("plan_id"),
        "participant_id": plan.get("consumer_id"),
        "bytes_transferred": int(plan.get("progress_bytes") or 0),
        "duration_ms": max(duration_ms, 1),
        "avg_mbps": 0.0,
        "success": False,
        "error_code": type(exc).__name__,
        "error": str(exc),
        "output_path": None,
        "content_hash": plan.get("content_hash"),
        "actual_hash": None,
        "full_hash_verified": False,
        "partial_range": bool(plan.get("requested_offset") or (
            plan.get("requested_length") is not None
            and plan.get("total_bytes") is not None
            and int(plan.get("requested_length") or 0) != int(plan.get("total_bytes") or 0)
        )),
        "verification": "failed",
        "verified_chunk_count": 0,
        "chunk_count": None,
        "resumed_chunk_count": 0,
        "requested_offset": int(plan.get("requested_offset") or 0),
        "requested_length": int(plan.get("requested_length") or 0),
        "total_bytes": plan.get("total_bytes"),
        "providers_used": {},
        "providers_failed": sorted(providers_failed),
    }


def execute_plan(
    plan: dict[str, Any],
    output_dir: Path,
    control_url: str,
    api_key: Optional[str] = None,
    report_timeout: int = 20,
    no_report: bool = False,
    *,
    node_token: Optional[str] = None,
    worker_id: Optional[str] = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    timeout: Optional[int] = None,
    provider_timeout: int = 60,
    already_claimed: bool = False,
    data_ca_file: Optional[str] = None,
    control_ca_file: Optional[str] = None,
) -> dict[str, Any]:
    if not isinstance(plan, dict) or not plan.get("plan_id"):
        raise WorkerError("cannot execute a plan without plan_id")
    consumer_id = str(plan.get("consumer_id") or "consumer")
    effective_worker_id = _worker_id(consumer_id, worker_id)
    request_timeout = timeout or report_timeout
    control_ca_kwargs: dict[str, Any] = (
        {"ca_file": control_ca_file} if control_ca_file else {}
    )
    claimed = dict(plan) if already_claimed else claim_plan(
        control_url,
        str(plan["plan_id"]),
        effective_worker_id,
        node_token=node_token,
        api_key=api_key,
        lease_seconds=lease_seconds,
        timeout=request_timeout,
        **control_ca_kwargs,
    )
    if str(claimed.get("consumer_id") or "") != consumer_id:
        raise WorkerError("claimed plan consumer_id does not match the listed plan")
    lease = _Lease(
        claimed,
        control_url=control_url,
        worker_id=effective_worker_id,
        node_token=node_token,
        api_key=api_key,
        lease_seconds=lease_seconds,
        timeout=request_timeout,
        control_ca_file=control_ca_file,
    )

    progress_state: dict[str, dict[str, Any]] = {}
    providers_failed: set[str] = set()
    batch_progress_supported = True

    def progress(event: dict[str, Any]) -> None:
        lease.ensure_current()
        chunk_id = str(event["chunk_id"])
        previous = progress_state.get(chunk_id)
        if previous and previous.get("status") == "completed" and event.get("status") == "completed":
            return
        try:
            response = update_chunk_progress(
                control_url,
                str(claimed["plan_id"]),
                chunk_id,
                worker_id=effective_worker_id,
                bytes_completed=int(event.get("bytes_completed") or 0),
                status=str(event["status"]),
                attempt_scope=str(event["attempt_scope"]),
                attempt_id=str(event["attempt_id"]),
                provider_id=str(event["provider_id"]),
                node_token=node_token,
                api_key=api_key,
                error_code=event.get("error_code"),
                error_message=(str(event.get("error_message"))[:2048] if event.get("error_message") else None),
                endpoint_candidate_index=event.get("endpoint_candidate_index"),
                resumed=bool(event.get("resumed")),
                timeout=request_timeout,
                **control_ca_kwargs,
            )
        except WorkerError as exc:
            if exc.status_code == 409:
                try:
                    lease.probe()
                except WorkerError:
                    pass
            # A resumed local checkpoint may replay a completion already recorded remotely.
            if exc.status_code == 409 and event.get("status") == "completed" and event.get("resumed"):
                return
            raise
        progress_state[chunk_id] = response
        if event.get("attempt_scope") == "provider" and event.get("status") == "failed":
            providers_failed.add(str(event["provider_id"]))

    def progress_batch(events: list[dict[str, Any]]) -> None:
        nonlocal batch_progress_supported
        if not events:
            return
        if not batch_progress_supported or len(events) == 1:
            for event in events:
                progress(event)
            return
        lease.ensure_current()
        items: list[dict[str, Any]] = []
        filtered_events: list[dict[str, Any]] = []
        for event in events:
            chunk_id = str(event["chunk_id"])
            previous = progress_state.get(chunk_id)
            if previous and previous.get("status") == "completed" and event.get("status") == "completed":
                continue
            filtered_events.append(event)
            items.append(
                {
                    "chunk_id": chunk_id,
                    "worker_id": effective_worker_id,
                    "bytes_completed": int(event.get("bytes_completed") or 0),
                    "status": str(event["status"]),
                    "attempt_scope": str(event["attempt_scope"]),
                    "attempt_id": str(event["attempt_id"]),
                    "provider_id": str(event["provider_id"]),
                    "endpoint_candidate_index": event.get("endpoint_candidate_index"),
                    "resumed": bool(event.get("resumed")),
                    "error_code": event.get("error_code"),
                    "error_message": (
                        str(event.get("error_message"))[:2048]
                        if event.get("error_message")
                        else None
                    ),
                }
            )
        if not items:
            return
        plan_path = urllib.parse.quote(str(claimed["plan_id"]), safe="")
        url = f"{_api_base(control_url)}/transfers/plans/{plan_path}/chunks/progress-batch"
        for start_idx in range(0, len(items), 256):
            batch_items = items[start_idx : start_idx + 256]
            batch_events = filtered_events[start_idx : start_idx + 256]
            try:
                request_json(
                    "PUT",
                    url,
                    {"items": batch_items},
                    api_key=api_key,
                    node_token=node_token,
                    timeout=request_timeout,
                    **control_ca_kwargs,
                )
            except WorkerError as exc:
                if exc.status_code in {404, 405}:
                    # Older control plane without batch progress endpoint: fall back cleanly.
                    batch_progress_supported = False
                    for event in filtered_events[start_idx:]:
                        progress(event)
                    return
                if exc.status_code == 409:
                    try:
                        lease.probe()
                    except WorkerError:
                        pass
                raise
            for event in batch_events:
                progress_state[str(event["chunk_id"])] = {"status": str(event["status"])}

    started = time.monotonic()
    lease.start()
    try:
        try:
            download_kwargs: dict[str, Any] = (
                {"ca_file": data_ca_file} if data_ca_file else {}
            )
            report = download_from_plan(
                claimed,
                output_dir,
                progress_callback=progress,
                batch_progress_callback=progress_batch,
                token_resolver=lease.token,
                continue_callback=lease.ensure_current,
                timeout=provider_timeout,
                **download_kwargs,
            )
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            report = _failure_report(
                lease.plan,
                exc,
                duration_ms,
                providers_failed=providers_failed,
            )
    finally:
        lease.stop()

    interrupted = lease.interrupted_status in {"paused", "cancelled"}
    report["providers_failed"] = sorted(
        providers_failed | set(report.get("providers_failed") or [])
    )
    if interrupted:
        report["interrupted_status"] = lease.interrupted_status
        report["error_code"] = f"plan_{lease.interrupted_status}"
    if not no_report and report.get("plan_id") and not interrupted:
        try:
            report["control_report"] = post_report(
                report_url_for_plan(control_url, str(report["plan_id"])),
                report,
                node_token=node_token,
                api_key=api_key,
                timeout=report_timeout,
                **control_ca_kwargs,
            )
        except Exception as exc:
            report["report_error"] = str(exc)
            if report.get("success"):
                report["success"] = False
                report["error_code"] = "report_failed"
    return report


def run_once(
    control_url: str,
    consumer_id: str,
    output_dir: Path,
    api_key: Optional[str] = None,
    limit: int = 10,
    timeout: int = 20,
    no_report: bool = False,
    *,
    node_token: Optional[str] = None,
    worker_id: Optional[str] = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    provider_timeout: int = 60,
    data_ca_file: Optional[str] = None,
    control_ca_file: Optional[str] = None,
) -> list[dict[str, Any]]:
    effective_worker_id = _worker_id(consumer_id, worker_id)
    control_ca_kwargs: dict[str, Any] = (
        {"ca_file": control_ca_file} if control_ca_file else {}
    )
    plans = list_active_plans(
        control_url,
        consumer_id,
        node_token=node_token,
        api_key=api_key,
        limit=limit,
        timeout=timeout,
        worker_id=effective_worker_id,
        **control_ca_kwargs,
    )
    results: list[dict[str, Any]] = []
    for plan in plans:
        if str(plan.get("consumer_id") or "") != consumer_id:
            results.append(
                {
                    "plan_id": plan.get("plan_id"),
                    "success": False,
                    "error_code": "consumer_mismatch",
                    "error": "control plane returned a plan for another consumer",
                }
            )
            continue
        try:
            exec_ca_kwargs: dict[str, Any] = {}
            if data_ca_file:
                exec_ca_kwargs["data_ca_file"] = data_ca_file
            if control_ca_file:
                exec_ca_kwargs["control_ca_file"] = control_ca_file
            results.append(
                execute_plan(
                    plan,
                    output_dir=output_dir,
                    control_url=control_url,
                    node_token=node_token,
                    api_key=api_key,
                    worker_id=effective_worker_id,
                    lease_seconds=lease_seconds,
                    report_timeout=timeout,
                    timeout=timeout,
                    provider_timeout=provider_timeout,
                    no_report=no_report,
                    **exec_ca_kwargs,
                )
            )
        except Exception as exc:
            results.append(
                {
                    "plan_id": plan.get("plan_id"),
                    "success": False,
                    "error_code": type(exc).__name__,
                    "error": str(exc),
                }
            )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Poll and execute VPSAggregation consumer download plans")
    parser.add_argument("--control-url", default=os.environ.get("VPSAGG_CONTROL_URL", "http://127.0.0.1:34011"), help="Control-plane API base URL")
    parser.add_argument("--consumer-id", default=os.environ.get("VPSAGG_NODE_ID"), required=not os.environ.get("VPSAGG_NODE_ID"), help="Consumer node_id")
    parser.add_argument("--node-token", default=os.environ.get("VPSAGG_NODE_TOKEN"), help="Per-node control-plane token")
    parser.add_argument("--api-key", dest="legacy_api_key", default=os.environ.get("VPSAGG_NODE_API_KEY"), help=argparse.SUPPRESS)
    parser.add_argument("--worker-id", default=os.environ.get("VPSAGG_WORKER_ID"), help="Stable lease owner ID")
    parser.add_argument("--output-dir", type=Path, default=Path(os.environ.get("VPSAGG_DOWNLOAD_DIR", "./downloads")), help="Download output directory")
    parser.add_argument("--limit", type=int, default=10, help="Max plans per polling cycle")
    parser.add_argument("--interval", type=float, default=30.0, help="Polling interval seconds")
    parser.add_argument("--lease-seconds", type=int, default=DEFAULT_LEASE_SECONDS, help="Plan lease duration, 15-900 seconds")
    parser.add_argument("--timeout", type=int, default=20, help="Control-plane HTTP timeout seconds")
    parser.add_argument("--provider-timeout", type=int, default=60, help="Provider HTTP timeout seconds")
    parser.add_argument("--once", action="store_true", help="Run one polling cycle and exit")
    parser.add_argument("--no-report", action="store_true", help="Do not POST the final transfer report")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    args = parser.parse_args()
    if not 15 <= args.lease_seconds <= 900:
        parser.error("--lease-seconds must be between 15 and 900")

    try:
        while True:
            results = run_once(
                args.control_url,
                args.consumer_id,
                output_dir=args.output_dir,
                node_token=args.node_token,
                api_key=args.legacy_api_key,
                worker_id=args.worker_id,
                lease_seconds=args.lease_seconds,
                limit=args.limit,
                timeout=args.timeout,
                provider_timeout=args.provider_timeout,
                no_report=args.no_report,
            )
            print(json.dumps({"consumer_id": args.consumer_id, "results": results}, ensure_ascii=False, indent=2 if args.pretty else None))
            if args.once:
                return 0 if all(result.get("success") for result in results) else 2 if results else 0
            time.sleep(args.interval)
    except WorkerError as exc:
        print(json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
