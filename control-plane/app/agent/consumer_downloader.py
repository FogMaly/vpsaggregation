"""Consumer data plane for whole-file and resumable HTTP Range plans."""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import ssl
import stat
import statistics
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace as dataclass_replace
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from app.agent.data_endpoint_policy import (
    is_reverse_relay_endpoint,
    data_endpoint_path_type,
    data_endpoint_transport_security,
    is_loopback_host,
    is_overlay_address,
    is_safe_control_endpoint,
    is_safe_data_endpoint,
)
from app.agent.library_path import (
    CAS_DIRNAME,
    DEFAULT_VOLUME_RESERVE_BYTES,
    TargetFolderError,
    VolumePlacementTarget,
    file_into_account_volume,
    file_into_library,
    parse_octal_mode,
    parse_volume_roots,
    resolve_owner_ids,
    resolve_volume_folder_routing,
    select_volume_root,
)
from app.agent.tailscale_localapi import (
    TailscaleDialStream,
    TailscaleLocalAPI,
    TailscaleLocalAPIError,
)

READ_SIZE = 1024 * 1024
DEFAULT_TIMEOUT = 60
MAX_PARALLELISM = 256
MAX_SELECTED_PROVIDERS = 256
MAX_ENDPOINT_CANDIDATES = 8
MAX_ENDPOINT_FAILOVER_EVIDENCE = 128
MAX_PLAN_CHUNKS = 65536
MAX_REPORT_RESPONSE_BYTES = 1024 * 1024
MAX_RESOURCE_ID_LENGTH = 64
MAX_ENDPOINT_LENGTH = 2048
MAX_CHECKPOINT_BYTES = 32 * 1024 * 1024
CHECKPOINT_VERSION = 2
CHECKPOINT_FLUSH_CHUNKS = 32
CHECKPOINT_FLUSH_BYTES = 1024 * 1024 * 1024
# Hash-verified chunks of a full-object plan are reported once they are durable,
# so bound how long a completed chunk may wait for the next snapshot.
CHECKPOINT_FLUSH_SECONDS = 2.0
# Dynamic chunk scheduling, used only when the control plane advertises
# chunk_reassignment.  A free Provider lane takes the next queued chunk even
# when another Provider was planned for it, and once the queue is empty an idle
# lane may race a straggling chunk.
SCHEDULER_POLL_SECONDS = 0.5
HEDGE_MIN_ELAPSED_SECONDS = 15.0
HEDGE_MEDIAN_FACTOR = 2.0
# A Provider that fails this many chunk attempts in a row is used only when no
# other Provider can take the chunk.
PROVIDER_BENCH_FAILURES = 3
# IDM-style range splitting: once no unstarted chunk is left, an idle lane cuts
# the in-flight range with the most time left and downloads its far part.
# Each side of a cut keeps at least MIN_SPLIT_BYTES; cuts sit on
# SPLIT_ALIGN_BYTES boundaries ahead of the bytes already received.
MIN_SPLIT_BYTES = 2 * 1024 * 1024
SPLIT_ALIGN_BYTES = 64 * 1024
MIN_ADAPTIVE_RANGE_BYTES = 64 * 1024
# Start conservatively.  A new range needs a fresh Overlay dial, and a large
# first response can exceed the socket's idle timeout before the worker has
# any throughput observation from which to size later ranges.
INITIAL_ADAPTIVE_RANGE_BYTES = 256 * 1024
# Direct HTTPS has no per-request Overlay dial, and pooled connections keep
# their congestion window between segments, so it can start larger.
INITIAL_HTTPS_ADAPTIVE_RANGE_BYTES = 2 * 1024 * 1024
MAX_ADAPTIVE_RANGE_BYTES = 8 * 1024 * 1024
# Providers close idle sockets after their 10-second socket timeout. Retire
# pooled connections well before that so reuse rarely races a server close.
HTTPS_KEEPALIVE_IDLE_SECONDS = 5.0
MAX_IDLE_HTTPS_CONNECTIONS_PER_ENDPOINT = 16
# Keep a completed request comfortably inside the worker's 45-second token
# renewal window while amortizing one costly DERP/LocalAPI dial across enough
# payload to make progress on high-latency relayed paths.
ADAPTIVE_RANGE_TARGET_SECONDS = 20.0
MAX_ADAPTIVE_RANGE_RETRIES = 12
MAX_ADAPTIVE_RANGE_RETRY_ELAPSED_SECONDS = 15 * 60.0
ADAPTIVE_RANGE_RETRY_BASE_SECONDS = 0.25
ADAPTIVE_RANGE_RETRY_MAX_SECONDS = 5.0
DEFAULT_LOCALAPI_REQUESTS_PER_PROVIDER = 2
MAX_LOCALAPI_REQUESTS_PER_PROVIDER = 8
_RETRYABLE_LOCALAPI_RANGE_CODES = frozenset(
    {
        "localapi_io_error",
        "localapi_timeout",
        "localapi_unavailable",
    }
)
_CONTENT_RANGE_RE = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$", re.IGNORECASE)
_HEADSCALE_PEER_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")
_HTTP_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_ENDPOINT_PATH_TYPES = frozenset({"advertised", "public", "overlay", "relay", "lan", "unknown"})
_OVERLAY_CONTRACT_FIELDS = frozenset(
    {
        "transport_mode",
        "overlay_provider",
        "expected_provider_peer_id",
        "expected_consumer_peer_id",
        "expected_address",
    }
)
_IDENTITY_SNAPSHOT_FIELDS = frozenset(
    {"overlay_provider", "expected_provider_peer_id", "expected_consumer_peer_id"}
)
_LOCALAPI_ONLY_FIELDS = frozenset({"transport_mode", "expected_address"})

# Type aliases are evaluated at import time even with postponed annotations.
# DSM 7 can still ship Python 3.8, where builtin generics such as dict[str]
# are not subscriptable. Keep the runtime alias compatible without weakening
# the annotations used elsewhere.
ProgressCallback = Callable[[Dict[str, Any]], None]
TokenResolver = Callable[[str], Optional[str]]
ContinueCallback = Callable[[], None]
RangeProgressCallback = Callable[[int, str], None]


class DownloadError(RuntimeError):
    """Base exception for a plan that could not be downloaded safely."""


class RangeResponseError(DownloadError):
    """A provider returned a response that did not match the requested range."""

    def __init__(
        self,
        message: str,
        *,
        bytes_completed: int = 0,
        retryable: bool = False,
    ):
        super().__init__(message)
        self.bytes_completed = bytes_completed
        self.retryable = retryable


class ChunkIntegrityError(DownloadError):
    """A range or final file failed an advertised SHA-256 check."""

    def __init__(self, message: str, *, bytes_completed: int = 0):
        super().__init__(message)
        self.bytes_completed = bytes_completed


class ProgressCallbackError(DownloadError):
    """The control-plane progress callback failed."""


class _AttemptSuperseded(DownloadError):
    """Another attempt already completed this chunk; stop without failing."""


class _ProviderAttemptFailed(Exception):
    """Every endpoint of one Provider failed this chunk attempt."""

    def __init__(self, error: BaseException):
        super().__init__(str(error))
        self.error = error


class DownloadInterrupted(DownloadError):
    """The control plane paused, cancelled, or otherwise stopped a download."""


@dataclass(frozen=True)
class EndpointCandidate:
    url: str
    path_type: str
    transport_security: str
    candidate_index: int
    transport_mode: str = "https"
    overlay_provider: Optional[str] = None
    expected_provider_peer_id: Optional[str] = None
    expected_consumer_peer_id: Optional[str] = None
    expected_address: Optional[str] = None


@dataclass(frozen=True)
class Provider:
    provider_id: str
    endpoint_candidates: tuple[EndpointCandidate, ...]
    parallelism_cap: int = 1

    @property
    def endpoint(self) -> str:
        """Compatibility accessor for callers that still expect one endpoint."""
        return self.endpoint_candidates[0].url


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    ordinal: int
    offset: int
    length: int
    provider_id: str
    alternate_provider_ids: tuple[str, ...]
    sha256: Optional[str]

    @property
    def key(self) -> str:
        return f"{self.chunk_id}:{self.offset}:{self.length}"


def _chmod_private(descriptor: int, mode: int = 0o600) -> None:
    if hasattr(os, "fchmod"):
        os.fchmod(descriptor, mode)


def _open_private_regular(path: Path, flags: int, mode: int = 0o600) -> int:
    descriptor = os.open(
        path,
        flags
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0),
        mode,
    )
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("download state must be a regular file")
        _chmod_private(descriptor, 0o600)
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _open_readonly_regular(path: Path) -> int:
    descriptor = os.open(
        path,
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("download state must be a regular file")
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    descriptor = _open_readonly_regular(path)
    with os.fdopen(descriptor, "rb") as handle:
        for chunk in iter(lambda: handle.read(READ_SIZE), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def normalize_hash(value: str) -> str:
    text = str(value).strip()
    prefix, separator, digest = text.partition(":")
    if separator and prefix.lower() == "sha256":
        return f"sha256:{digest.lower()}"
    if len(text) == 64 and all(character in "0123456789abcdefABCDEF" for character in text):
        return f"sha256:{text.lower()}"
    return text


def _sha256_digest(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    normalized = normalize_hash(str(value))
    prefix, separator, digest = normalized.partition(":")
    if not separator or prefix != "sha256" or len(digest) != 64:
        raise ValueError("chunk sha256 must contain exactly 64 hexadecimal characters")
    if any(character not in "0123456789abcdef" for character in digest):
        raise ValueError("chunk sha256 must contain exactly 64 hexadecimal characters")
    return digest


def _plan_content_hash(plan: dict[str, Any]) -> str:
    normalized = normalize_hash(str(plan.get("content_hash") or ""))
    digest = _sha256_digest(normalized)
    if digest is None:
        raise ValueError("download plan content_hash must be a sha256 digest")
    return f"sha256:{digest}"


def load_plan(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("download plan must be a JSON object")
    return payload


def _json_value(value: Any, expected_type: type, field_name: str, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"download plan {field_name} is not valid JSON") from exc
    if not isinstance(value, expected_type):
        raise ValueError(f"download plan {field_name} has the wrong type")
    return value


def _is_legacy_whole_file_marker(chunks: list[Any], content_hash: str) -> bool:
    """Recognize the pre-range chunks_json manifest without weakening new chunks."""
    if len(chunks) != 1 or not isinstance(chunks[0], dict):
        return False
    marker = chunks[0]
    if marker.get("mode") != "whole_file" or "offset" in marker or "length" in marker:
        return False
    marker_hash = marker.get("content_hash")
    if marker_hash is not None and normalize_hash(str(marker_hash)) != content_hash:
        raise ValueError("legacy whole-file chunk content_hash does not match the plan")
    for field_name in ("size_bytes", "chunk_size"):
        value = marker.get(field_name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"legacy whole-file chunk {field_name} must be a non-negative integer")
    return True


def selected_providers(plan: dict) -> list[dict[str, Any]]:
    raw = plan.get("selected_nodes")
    if raw is None:
        raw = plan.get("selected_providers")
    if raw is None:
        raw = plan.get("selected_providers_json")
    providers = _json_value(raw, list, "selected_providers_json", [])
    if not providers:
        raise ValueError("download plan has no selected nodes")
    if len(providers) > MAX_SELECTED_PROVIDERS:
        raise ValueError("download plan has too many selected nodes")
    if not all(isinstance(provider, dict) for provider in providers):
        raise ValueError("download plan providers must be objects")
    return providers


def first_provider(plan: dict) -> dict:
    return selected_providers(plan)[0]


def _candidate_peer_id(value: Any, field_name: str, provider_id: str) -> str:
    if (
        not isinstance(value, str)
        or value != value.strip()
        or not _HEADSCALE_PEER_ID_RE.fullmatch(value)
        or int(value) > (1 << 63) - 1
    ):
        raise ValueError(
            f"provider {provider_id} endpoint candidate has an invalid {field_name}"
        )
    return value


def _candidate_direct_https_node_id(value: Any, field_name: str, provider_id: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 128
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise ValueError(
            f"provider {provider_id} endpoint candidate has an invalid {field_name}"
        )
    return value


def _candidate_overlay_address(value: Any, provider_id: str) -> str:
    if not isinstance(value, str) or value != value.strip() or "%" in value:
        raise ValueError(
            f"provider {provider_id} endpoint candidate has an invalid expected_address"
        )
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError(
            f"provider {provider_id} endpoint candidate has an invalid expected_address"
        ) from exc
    canonical = address.compressed
    if value != canonical or not is_overlay_address(canonical):
        raise ValueError(
            f"provider {provider_id} endpoint candidate has an invalid expected_address"
        )
    return canonical


def _endpoint_candidate(
    value: Any,
    *,
    provider_id: str,
    candidate_index: int,
    allow_loopback: bool,
) -> EndpointCandidate:
    if isinstance(value, str):
        endpoint = value.strip()
        contract: dict[str, Any] = {}
    elif isinstance(value, dict):
        endpoint = str(value.get("url") or value.get("endpoint") or "").strip()
        contract = value
    else:
        raise ValueError(f"provider {provider_id} endpoint candidates must be strings or objects")
    if len(endpoint) > MAX_ENDPOINT_LENGTH:
        raise ValueError(f"provider {provider_id} endpoint candidate is too long")
    parsed = urllib.parse.urlsplit(endpoint)
    try:
        parsed_port_valid = parsed.port is not None or parsed.netloc != ""
    except ValueError:
        parsed_port_valid = False
    localapi_url_shape = bool(
        endpoint
        and not any(
            ord(character) < 0x20 or ord(character) == 0x7F
            for character in endpoint
        )
        and parsed.scheme == "http"
        and parsed.hostname
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
        and parsed_port_valid
        and is_overlay_address(parsed.hostname)
    )
    if not localapi_url_shape and not is_safe_data_endpoint(
        endpoint,
        allow_loopback=allow_loopback,
    ):
        raise ValueError(
            f"provider {provider_id} has an unsafe or unencrypted HTTP endpoint"
        )
    # Plans can contain provider-originated metadata. Recompute path evidence
    # from the URL instead of trusting an arbitrary label in that metadata.
    path_type = data_endpoint_path_type(endpoint)
    if path_type not in _ENDPOINT_PATH_TYPES:
        raise ValueError(f"provider {provider_id} endpoint candidate has an invalid path_type")
    hostname = parsed.hostname or ""
    overlay_values = {field_name for field_name in _OVERLAY_CONTRACT_FIELDS if field_name in contract}

    if parsed.scheme == "https":
        if overlay_values & _LOCALAPI_ONLY_FIELDS:
            raise ValueError(
                f"provider {provider_id} HTTPS endpoint candidate must not carry a LocalAPI contract"
            )
        snapshot_values = overlay_values & _IDENTITY_SNAPSHOT_FIELDS
        if snapshot_values and snapshot_values != _IDENTITY_SNAPSHOT_FIELDS:
            raise ValueError(
                f"provider {provider_id} HTTPS endpoint candidate has an incomplete identity snapshot"
            )
        transport_mode = "https"
        if snapshot_values:
            raw_overlay_provider = contract.get("overlay_provider")
            if raw_overlay_provider == "headscale":
                overlay_provider = "headscale"
                expected_provider_peer_id = _candidate_peer_id(
                    contract.get("expected_provider_peer_id"),
                    "expected_provider_peer_id",
                    provider_id,
                )
                expected_consumer_peer_id = _candidate_peer_id(
                    contract.get("expected_consumer_peer_id"),
                    "expected_consumer_peer_id",
                    provider_id,
                )
            elif raw_overlay_provider == "direct_https":
                overlay_provider = "direct_https"
                expected_provider_peer_id = _candidate_direct_https_node_id(
                    contract.get("expected_provider_peer_id"),
                    "expected_provider_peer_id",
                    provider_id,
                )
                expected_consumer_peer_id = _candidate_direct_https_node_id(
                    contract.get("expected_consumer_peer_id"),
                    "expected_consumer_peer_id",
                    provider_id,
                )
                if expected_provider_peer_id != provider_id:
                    raise ValueError(
                        f"provider {provider_id} direct_https expected_provider_peer_id does not match provider_id"
                    )
            else:
                raise ValueError(
                    f"provider {provider_id} endpoint candidate has an invalid overlay_provider"
                )
            if expected_provider_peer_id == expected_consumer_peer_id:
                raise ValueError(
                    f"provider {provider_id} HTTPS identity snapshot cannot reference self"
                )
        else:
            overlay_provider = None
            expected_provider_peer_id = None
            expected_consumer_peer_id = None
        expected_address = None
    elif is_loopback_host(hostname):
        if overlay_values:
            raise ValueError(
                f"provider {provider_id} loopback endpoint candidate must not carry a LocalAPI contract"
            )
        transport_mode = "loopback"
        overlay_provider = None
        expected_provider_peer_id = None
        expected_consumer_peer_id = None
        expected_address = None
    else:
        if parsed.scheme != "http" or not is_overlay_address(hostname):
            raise ValueError(
                f"provider {provider_id} has an unsafe or unencrypted HTTP endpoint"
            )
        if not isinstance(value, dict) or overlay_values != _OVERLAY_CONTRACT_FIELDS:
            raise ValueError(
                f"provider {provider_id} cleartext Overlay endpoint is missing its LocalAPI identity contract"
            )
        if contract.get("transport_mode") != "tailscale_localapi":
            raise ValueError(
                f"provider {provider_id} endpoint candidate has an invalid transport_mode"
            )
        if contract.get("overlay_provider") != "headscale":
            raise ValueError(
                f"provider {provider_id} endpoint candidate has an invalid overlay_provider"
            )
        expected_address = _candidate_overlay_address(
            contract.get("expected_address"),
            provider_id,
        )
        try:
            canonical_hostname = ipaddress.ip_address(hostname).compressed
        except ValueError as exc:  # defensive; is_overlay_address already checked
            raise ValueError(
                f"provider {provider_id} endpoint hostname is not a literal Overlay address"
            ) from exc
        if hostname != canonical_hostname or hostname != expected_address:
            raise ValueError(
                f"provider {provider_id} endpoint hostname does not match expected_address"
            )
        expected_provider_peer_id = _candidate_peer_id(
            contract.get("expected_provider_peer_id"),
            "expected_provider_peer_id",
            provider_id,
        )
        expected_consumer_peer_id = _candidate_peer_id(
            contract.get("expected_consumer_peer_id"),
            "expected_consumer_peer_id",
            provider_id,
        )
        if expected_provider_peer_id == expected_consumer_peer_id:
            raise ValueError(
                f"provider {provider_id} endpoint candidate cannot dial its own Headscale identity"
            )
        transport_mode = "tailscale_localapi"
        overlay_provider = "headscale"
    return EndpointCandidate(
        url=endpoint,
        path_type=path_type,
        transport_security=(
            "wireguard"
            if transport_mode == "tailscale_localapi"
            else data_endpoint_transport_security(endpoint)
        ),
        candidate_index=candidate_index,
        transport_mode=transport_mode,
        overlay_provider=overlay_provider,
        expected_provider_peer_id=expected_provider_peer_id,
        expected_consumer_peer_id=expected_consumer_peer_id,
        expected_address=expected_address,
    )


def _provider_parallelism_cap(raw: dict[str, Any]) -> int:
    """Read a persisted scheduling cap without trusting malformed payloads."""
    allocation = raw.get("rate_allocation")
    if isinstance(allocation, str):
        try:
            allocation = json.loads(allocation)
        except (TypeError, json.JSONDecodeError):
            return 1
    if not isinstance(allocation, dict):
        return 1
    value = allocation.get("parallelism_cap")
    if isinstance(value, bool) or not isinstance(value, int):
        return 1
    if value < 1 or value > MAX_PARALLELISM:
        return 1
    return value


def _providers(plan: dict) -> dict[str, Provider]:
    consumer_id = str(plan.get("consumer_id") or "").strip()
    if not consumer_id or len(consumer_id) > MAX_RESOURCE_ID_LENGTH:
        raise ValueError("download plan requires consumer_id")
    result: dict[str, Provider] = {}
    for raw in selected_providers(plan):
        provider_id = str(raw.get("provider_id") or raw.get("node_id") or "").strip()
        endpoint = str(raw.get("endpoint") or raw.get("endpoint_hint") or "").strip()
        if not provider_id or len(provider_id) > MAX_RESOURCE_ID_LENGTH:
            raise ValueError("each selected provider requires provider_id and endpoint")
        if provider_id in result:
            raise ValueError(f"download plan contains duplicate provider {provider_id}")
        raw_candidates = raw.get("endpoint_candidates")
        if raw_candidates is None:
            candidates: list[Any] = []
        else:
            candidates = _json_value(
                raw_candidates,
                list,
                f"provider {provider_id} endpoint_candidates",
                [],
            )
        if len(candidates) > MAX_ENDPOINT_CANDIDATES:
            raise ValueError(f"provider {provider_id} has too many endpoint candidates")
        candidate_urls = {
            (str(item.get("url") or item.get("endpoint") or "").strip() if isinstance(item, dict) else str(item).strip())
            for item in candidates
            if isinstance(item, (dict, str))
        }
        if endpoint and endpoint not in candidate_urls:
            candidates.append({"url": endpoint, "path_type": "advertised"})
        if not candidates:
            raise ValueError("each selected provider requires provider_id and endpoint")
        if len(candidates) > MAX_ENDPOINT_CANDIDATES:
            raise ValueError(f"provider {provider_id} has too many endpoint candidates")

        normalized: list[EndpointCandidate] = []
        seen_urls: set[str] = set()
        for index, candidate in enumerate(candidates):
            parsed_candidate = _endpoint_candidate(
                candidate,
                provider_id=provider_id,
                candidate_index=index,
                allow_loopback=provider_id == consumer_id,
            )
            if parsed_candidate.url in seen_urls:
                continue
            seen_urls.add(parsed_candidate.url)
            normalized.append(parsed_candidate)
        if not normalized:
            raise ValueError(f"provider {provider_id} has no usable endpoint candidates")
        result[provider_id] = Provider(
            provider_id=provider_id,
            endpoint_candidates=tuple(normalized),
            parallelism_cap=_provider_parallelism_cap(raw),
        )
    return result


def _tokens(plan: dict) -> dict[str, Any]:
    raw = plan.get("auth_tokens")
    if raw is None:
        raw = plan.get("auth_tokens_json")
    return _json_value(raw, dict, "auth_tokens_json", {})


def token_for_provider(plan: dict, provider_id: str) -> Optional[str]:
    token_entry = _tokens(plan).get(provider_id)
    if isinstance(token_entry, dict):
        token_entry = token_entry.get("token")
    if isinstance(token_entry, str) and token_entry:
        return token_entry
    return None


def _alternate_ids(raw: dict[str, Any]) -> tuple[str, ...]:
    values = raw.get("alternate_provider_ids")
    if values is None:
        values = raw.get("alternate_provider_ids_json")
    parsed = _json_value(values, list, "alternate_provider_ids", [])
    result = tuple(str(value).strip() for value in parsed if str(value).strip())
    if any(len(value) > MAX_RESOURCE_ID_LENGTH for value in result):
        raise ValueError("alternate provider identifier is too long")
    return result


def _chunks(plan: dict, providers: dict[str, Provider]) -> list[Chunk]:
    raw = plan.get("chunks")
    if raw is None:
        raw = plan.get("chunks_json")
    values = _json_value(raw, list, "chunks_json", [])
    if len(values) > MAX_PLAN_CHUNKS:
        raise ValueError("download plan has too many chunks")
    chunks: list[Chunk] = []
    seen_ids: set[str] = set()
    seen_ordinals: set[int] = set()
    for index, value in enumerate(values):
        if not isinstance(value, dict):
            raise ValueError("download plan chunks must be objects")
        try:
            ordinal = int(value.get("ordinal", index))
            offset = int(value["offset"])
            length = int(value["length"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("each transfer chunk requires integer offset and length") from exc
        if ordinal < 0 or offset < 0 or length < 0:
            raise ValueError("chunk ordinal, offset, and length must be non-negative")
        if ordinal in seen_ordinals:
            raise ValueError("chunk ordinals must be unique")
        seen_ordinals.add(ordinal)
        provider_id = str(value.get("provider_id") or "").strip()
        if provider_id not in providers:
            raise ValueError(f"chunk {ordinal} references unknown provider {provider_id}")
        chunk_id = str(value.get("chunk_id") or f"chunk-{ordinal}").strip()
        if not chunk_id or len(chunk_id) > MAX_RESOURCE_ID_LENGTH or chunk_id in seen_ids:
            raise ValueError("chunk identifiers must be non-empty and unique")
        seen_ids.add(chunk_id)
        alternates = _alternate_ids(value)
        if any(provider_id_value not in providers for provider_id_value in alternates):
            raise ValueError(f"chunk {chunk_id} references an unknown alternate provider")
        chunks.append(
            Chunk(
                chunk_id=chunk_id,
                ordinal=ordinal,
                offset=offset,
                length=length,
                provider_id=provider_id,
                alternate_provider_ids=alternates,
                sha256=_sha256_digest(value.get("sha256")),
            )
        )

    chunks.sort(key=lambda item: (item.offset, item.ordinal))
    if not chunks:
        return []
    requested_offset = int(
        plan.get("requested_offset") if plan.get("requested_offset") is not None else chunks[0].offset
    )
    expected_offset = requested_offset
    for chunk in chunks:
        if chunk.offset != expected_offset:
            raise ValueError("download plan chunks must form one contiguous requested range")
        expected_offset += chunk.length
    requested_length = plan.get("requested_length")
    if requested_length is not None and int(requested_length) != expected_offset - requested_offset:
        raise ValueError("download plan chunks do not match requested_length")
    return chunks


def _provider_order(chunk: Chunk, providers: dict[str, Provider]) -> list[Provider]:
    ordered_ids = [chunk.provider_id, *chunk.alternate_provider_ids]
    result: list[Provider] = []
    seen: set[str] = set()
    for provider_id in ordered_ids:
        if provider_id not in seen and provider_id in providers:
            seen.add(provider_id)
            result.append(providers[provider_id])
    return result


def _request_headers(
    *,
    token: Optional[str],
    plan_id: Optional[str],
    consumer_id: Optional[str],
    byte_range: Optional[tuple[int, int]] = None,
) -> dict[str, str]:
    headers = {"Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if plan_id:
        headers["X-VPSAgg-Plan-ID"] = plan_id
    if consumer_id:
        headers["X-VPSAgg-Consumer-ID"] = consumer_id
    if byte_range is not None:
        headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
    return headers


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _should_use_public_ca_for_url(target_url: Optional[str]) -> bool:
    """Only allow public system root CAs for the control-plane desktop upload relay blob endpoint.

    Overseas Provider VPS nodes remain strictly pinned to the private Provider CA bundle.
    """
    raw = (target_url or "").strip()
    if not raw:
        return False
    if is_reverse_relay_endpoint(raw, os.environ.get("VPSAGG_REVERSE_RELAY_ORIGIN", "").strip()):
        return True
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != "https" or not parsed.path.startswith("/api/desktop/blob/"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    # The relay host is always allowed: the Synology reaches the control plane
    # by IP (VPSAGG_CONTROL_URL), while relay blob URLs use the public domain.
    allowed_hosts: set[str] = {"v.fogidc.com"}
    for env_key in ("VPSAGG_CONTROL_URL", "VPSAGG_PUBLIC_RELAY_HOSTS"):
        val = os.environ.get(env_key, "").strip()
        if not val:
            continue
        for token in val.split(","):
            token = token.strip()
            if not token:
                continue
            h = urllib.parse.urlsplit(token).hostname if "://" in token else token.split(":", 1)[0]
            if h:
                allowed_hosts.add(h.strip().lower())
    return host in allowed_hosts


_SSL_CONTEXT_CACHE_LOCK = threading.Lock()
_SSL_CONTEXT_CACHE: dict[tuple[bool, str, str], ssl.SSLContext] = {}


def _provider_ssl_context(
    ca_file: Optional[str] = None,
    *,
    target_url: Optional[str] = None,
) -> ssl.SSLContext:
    use_public = _should_use_public_ca_for_url(target_url)
    control_ca = os.environ.get("VPSAGG_CONTROL_CA_FILE", "").strip() if use_public else ""
    effective_ca = "" if use_public else (ca_file or "").strip()
    cache_key = (use_public, effective_ca, control_ca)
    with _SSL_CONTEXT_CACHE_LOCK:
        cached = _SSL_CONTEXT_CACHE.get(cache_key)
        if cached is not None:
            return cached
    if use_public:
        # Public roots for the relay's Let's Encrypt certificate; a private
        # control-plane CA is added to them rather than replacing them.
        context = ssl.create_default_context()
        if control_ca:
            context.load_verify_locations(cafile=control_ca)
    else:
        context = ssl.create_default_context(cafile=effective_ca or None)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    with _SSL_CONTEXT_CACHE_LOCK:
        if len(_SSL_CONTEXT_CACHE) >= 32:
            _SSL_CONTEXT_CACHE.clear()
        _SSL_CONTEXT_CACHE[cache_key] = context
    return context


def _open_provider_request(
    request: urllib.request.Request,
    *,
    timeout: int,
    ca_file: Optional[str] = None,
):
    """Open a token-bearing provider request without following redirects."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(
            context=_provider_ssl_context(ca_file, target_url=request.full_url)
        ),
        _RejectRedirects(),
    )
    return opener.open(request, timeout=timeout)


_HTTPSPoolKey = Tuple[str, int, str]


class _HTTPSConnectionPool:
    """Idle direct-HTTPS provider connections, checked out exclusively."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: dict[_HTTPSPoolKey, list[tuple[http.client.HTTPSConnection, float]]] = {}

    def checkout(self, key: _HTTPSPoolKey) -> Optional[http.client.HTTPSConnection]:
        stale: list[http.client.HTTPSConnection] = []
        found: Optional[http.client.HTTPSConnection] = None
        now = time.monotonic()
        with self._lock:
            entries = self._idle.get(key, [])
            while entries:
                connection, idle_since = entries.pop()
                if now - idle_since < HTTPS_KEEPALIVE_IDLE_SECONDS:
                    found = connection
                    break
                stale.append(connection)
            if not entries:
                self._idle.pop(key, None)
        for connection in stale:
            connection.close()
        return found

    def checkin(self, key: _HTTPSPoolKey, connection: http.client.HTTPSConnection) -> None:
        with self._lock:
            entries = self._idle.setdefault(key, [])
            if len(entries) < MAX_IDLE_HTTPS_CONNECTIONS_PER_ENDPOINT:
                entries.append((connection, time.monotonic()))
                return
        connection.close()

    def close_all(self) -> None:
        with self._lock:
            entries = [item for items in self._idle.values() for item in items]
            self._idle.clear()
        for connection, _ in entries:
            connection.close()


_https_connection_pool = _HTTPSConnectionPool()


def close_idle_provider_connections() -> None:
    """Close pooled provider sockets; used after a plan and by tests."""
    _https_connection_pool.close_all()


def _https_keepalive_enabled() -> bool:
    return os.environ.get("VPSAGG_PROVIDER_HTTPS_KEEPALIVE", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


# Errors that mean a reused socket was already closed by the provider or its
# TLS gateway before this request was answered. GET and HEAD are idempotent, so
# one retry on a fresh connection is safe.
_STALE_CONNECTION_ERRORS = (
    ConnectionError,
    http.client.BadStatusLine,
    ssl.SSLEOFError,
    ssl.SSLZeroReturnError,
)


class _OpenedProviderResponse:
    """One provider response plus redacted evidence and its transport owner."""

    def __init__(
        self,
        response: Any,
        *,
        transport_evidence: dict[str, Any],
        stream: Optional[TailscaleDialStream] = None,
        pooled_connection: Optional[http.client.HTTPSConnection] = None,
        pool_key: Optional[_HTTPSPoolKey] = None,
    ) -> None:
        self.response = response
        self.transport_evidence = transport_evidence
        self._stream = stream
        self._pooled_connection = pooled_connection
        self._pool_key = pool_key

    @property
    def status(self) -> int:
        value = getattr(self.response, "status", None)
        if value is None:
            value = self.response.getcode()
        return int(value)

    @property
    def headers(self):  # noqa: ANN201
        return self.response.headers

    def getcode(self) -> int:
        return self.status

    def read(self, size: int = -1) -> bytes:
        # http.client treats a negative amount as "until EOF", which never
        # arrives on a persistent connection; None reads to Content-Length.
        return self.response.read(None if size is None or size < 0 else size)

    def settimeout(self, value: float) -> None:
        if self._stream is not None:
            self._stream.settimeout(value)
            return
        # urllib's HTTPResponse keeps its connected socket under this standard
        # buffered-reader path. Refresh the timeout before every bounded read
        # so an absolute range deadline cannot be reset by earlier progress.
        raw = getattr(getattr(self.response, "fp", None), "raw", None)
        connection = getattr(raw, "_sock", None)
        if connection is not None and callable(getattr(connection, "settimeout", None)):
            connection.settimeout(value)

    def close(self) -> None:
        connection, self._pooled_connection = self._pooled_connection, None
        reusable = False
        try:
            if connection is not None:
                # HEAD and other zero-length bodies are complete without a
                # read; consume them so http.client marks the response closed.
                if not self.response.isclosed() and self.response.length == 0:
                    self.response.read()
                # Only a body consumed exactly to Content-Length leaves the
                # socket at a request boundary that is safe to reuse.
                reusable = self.response.isclosed() and not self.response.will_close
            self.response.close()
        finally:
            if self._stream is not None:
                self._stream.close()
            if connection is not None:
                if reusable and self._pool_key is not None:
                    _https_connection_pool.checkin(self._pool_key, connection)
                else:
                    connection.close()

    def __enter__(self) -> "_OpenedProviderResponse":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:  # noqa: ANN001
        self.close()


@dataclass(frozen=True)
class _ProviderResponseFraming:
    content_length: int
    content_range: Optional[str]
    content_encoding: str


def _single_provider_header(
    headers: Any,
    name: str,
    *,
    required: bool,
) -> Optional[str]:
    getter = getattr(headers, "get_all", None)
    if not callable(getter):
        raise RangeResponseError("provider response headers do not preserve duplicates")
    values = getter(name, [])
    if not isinstance(values, list):
        values = list(values)
    if not values:
        if required:
            raise RangeResponseError(f"provider response is missing {name}")
        return None
    if len(values) != 1 or not isinstance(values[0], str):
        raise RangeResponseError(f"provider response has duplicate {name}")
    value = values[0].strip()
    if not value or "," in value:
        raise RangeResponseError(f"provider response has ambiguous {name}")
    return value


def _validate_provider_response_framing(
    response: _OpenedProviderResponse,
    *,
    range_required: bool,
) -> _ProviderResponseFraming:
    """Validate deterministic response framing before reading any body byte."""
    transfer_encodings = response.headers.get_all("Transfer-Encoding", [])
    if transfer_encodings:
        # Provider data responses require a definite Content-Length.  Reject
        # chunked/other encodings and especially TE+CL ambiguity instead of
        # relying on different HTTP parsers to choose a precedence.
        raise RangeResponseError("provider response Transfer-Encoding is not supported")

    content_length_value = _single_provider_header(
        response.headers,
        "Content-Length",
        required=True,
    )
    assert content_length_value is not None
    if not content_length_value.isascii() or not content_length_value.isdigit():
        raise RangeResponseError("provider response has an invalid Content-Length")
    content_length = int(content_length_value)

    content_range = _single_provider_header(
        response.headers,
        "Content-Range",
        required=range_required,
    )
    if not range_required and content_range is not None:
        raise RangeResponseError("whole-file provider response must not include Content-Range")

    content_encoding_value = _single_provider_header(
        response.headers,
        "Content-Encoding",
        required=False,
    )
    content_encoding = (content_encoding_value or "identity").lower()
    if content_encoding != "identity":
        raise RangeResponseError("encoded provider responses are not supported")
    return _ProviderResponseFraming(
        content_length=content_length,
        content_range=content_range,
        content_encoding=content_encoding,
    )


def _candidate_transport_evidence(
    candidate: EndpointCandidate,
    stream: Optional[TailscaleDialStream] = None,
) -> dict[str, Any]:
    evidence: dict[str, Any] = {"transport_mode": candidate.transport_mode}
    if candidate.overlay_provider is not None:
        evidence["overlay_provider"] = candidate.overlay_provider
    if candidate.expected_provider_peer_id is not None:
        evidence["expected_provider_peer_id"] = candidate.expected_provider_peer_id
    if candidate.expected_consumer_peer_id is not None:
        evidence["expected_consumer_peer_id"] = candidate.expected_consumer_peer_id
    if candidate.expected_address is not None:
        evidence["expected_address"] = candidate.expected_address
    if stream is not None:
        evidence.update(
            {
                "observed_provider_peer_id": stream.peer_id,
                "observed_consumer_peer_id": stream.self_peer_id,
                "observed_address": stream.peer_address,
                "identity_verification": stream.identity_verification,
            }
        )
    return evidence


def _overlay_http_request_bytes(
    candidate: EndpointCandidate,
    method: str,
    headers: dict[str, str],
) -> bytes:
    if method not in {"GET", "HEAD"}:
        raise ValueError("Overlay provider method must be GET or HEAD")
    parsed = urllib.parse.urlsplit(candidate.url)
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Overlay provider URL changed after candidate validation")
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise ValueError("Overlay provider URL has an invalid port") from exc
    target = parsed.path or "/"
    if (
        not target.startswith("/")
        or len(target) > MAX_ENDPOINT_LENGTH
        or any(ord(character) < 0x21 or ord(character) == 0x7F for character in target)
    ):
        raise ValueError("Overlay provider request path is invalid")
    try:
        target.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("Overlay provider request path must be ASCII encoded") from exc

    host = parsed.hostname
    host_header = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    lines = [
        f"{method} {target} HTTP/1.1",
        f"Host: {host_header}",
        "Connection: close",
    ]
    forbidden = {"host", "connection", "content-length", "transfer-encoding"}
    for name, value in headers.items():
        if (
            not isinstance(name, str)
            or not _HTTP_HEADER_NAME_RE.fullmatch(name)
            or name.lower() in forbidden
            or not isinstance(value, str)
            or not value
            or len(value) > 8192
            or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
        ):
            raise ValueError("Overlay provider request header is invalid")
        try:
            value.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("Overlay provider request headers must be ASCII") from exc
        lines.append(f"{name}: {value}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    if len(request) > 32 * 1024:
        raise ValueError("Overlay provider request headers are too large")
    return request


def _open_pooled_https_request(
    candidate: EndpointCandidate,
    *,
    method: str,
    headers: dict[str, str],
    timeout: float,
    ca_file: Optional[str],
) -> _OpenedProviderResponse:
    """Send one request over a reusable, proxy-free, verified TLS connection."""
    parsed = urllib.parse.urlsplit(candidate.url)
    host = parsed.hostname
    if not host:
        raise ValueError("HTTPS candidate URL has no host")
    port = parsed.port or 443
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    use_public_ca = _should_use_public_ca_for_url(candidate.url)
    ca_pool_tag = (
        f"public:{os.environ.get('VPSAGG_CONTROL_CA_FILE', '').strip()}"
        if use_public_ca
        else (ca_file or "").strip()
    )
    key: _HTTPSPoolKey = (host.lower(), port, ca_pool_tag)
    request_timeout = max(float(timeout), 0.001)
    connection = _https_connection_pool.checkout(key)
    reused = connection is not None
    while True:
        if connection is None:
            connection = http.client.HTTPSConnection(
                host,
                port,
                timeout=request_timeout,
                context=_provider_ssl_context(ca_file, target_url=candidate.url),
            )
        try:
            if connection.sock is not None:
                connection.sock.settimeout(request_timeout)
            connection.request(method, target, headers=headers)
            response = connection.getresponse()
        except _STALE_CONNECTION_ERRORS:
            connection.close()
            if not reused:
                raise
            connection, reused = None, False
            continue
        except BaseException:
            connection.close()
            raise
        break
    status = int(response.status)
    if not 200 <= status < 300:
        # Match urllib with redirects rejected: every non-2xx is an HTTPError.
        response_headers = response.headers
        response.close()
        connection.close()
        raise urllib.error.HTTPError(
            candidate.url, status, response.reason, response_headers, None
        )
    evidence = _candidate_transport_evidence(candidate)
    evidence["connection_reused"] = reused
    return _OpenedProviderResponse(
        response,
        transport_evidence=evidence,
        pooled_connection=connection,
        pool_key=key,
    )


def _open_candidate_request(
    candidate: EndpointCandidate,
    *,
    method: str,
    headers: dict[str, str],
    token: Optional[str],
    timeout: float,
    ca_file: Optional[str] = None,
) -> _OpenedProviderResponse:
    """Open one request using exactly the candidate's verified transport."""
    parsed_candidate_url = urllib.parse.urlsplit(candidate.url)
    if candidate.transport_mode == "https":
        if parsed_candidate_url.scheme != "https":
            raise ValueError("HTTPS candidate transport does not match its URL")
    elif candidate.transport_mode == "loopback":
        if parsed_candidate_url.scheme != "http" or not is_loopback_host(
            parsed_candidate_url.hostname or ""
        ):
            raise ValueError("loopback candidate transport does not match its URL")
    elif candidate.transport_mode != "tailscale_localapi":
        raise ValueError("provider candidate has an unsupported transport mode")

    if candidate.transport_mode != "tailscale_localapi":
        request_headers = dict(headers)
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        effective_ca = (
            (ca_file or "").strip()
            or os.environ.get("VPSAGG_DATA_CA_FILE", "").strip()
            or None
        )
        if candidate.transport_mode == "https" and _https_keepalive_enabled():
            return _open_pooled_https_request(
                candidate,
                method=method,
                headers=request_headers,
                timeout=timeout,
                ca_file=effective_ca,
            )
        request = urllib.request.Request(
            candidate.url,
            headers=request_headers,
            method=method,
        )
        if effective_ca is not None:
            response = _open_provider_request(
                request, timeout=timeout, ca_file=effective_ca
            )
        else:
            response = _open_provider_request(request, timeout=timeout)
        return _OpenedProviderResponse(
            response,
            transport_evidence=_candidate_transport_evidence(candidate),
        )

    if not all(
        (
            candidate.expected_address,
            candidate.expected_provider_peer_id,
            candidate.expected_consumer_peer_id,
        )
    ):
        raise ValueError("Overlay endpoint lost its LocalAPI identity contract")
    localapi_timeout = min(max(float(timeout), 0.001), 30.0)
    configured_socket = os.environ.get("VPSAGG_TAILSCALE_SOCKET", "").strip()
    # An explicitly configured daemon is an isolation boundary, not a hint.
    # Never fall back to the host's default (and potentially personal) Tailnet
    # when the managed socket is absent, malformed, or unavailable.
    client = (
        TailscaleLocalAPI(configured_socket, timeout=localapi_timeout)
        if configured_socket
        else TailscaleLocalAPI(timeout=localapi_timeout)
    )
    # No provider credential has been constructed or written before this call
    # returns a verified HTTP 101 ts-dial stream.
    stream = client.dial_peer(
        candidate.expected_address,
        parsed_candidate_url.port or 80,
        expected_peer_id=candidate.expected_provider_peer_id,
        expected_self_peer_id=candidate.expected_consumer_peer_id,
    )
    if (
        stream.peer_id != candidate.expected_provider_peer_id
        or stream.self_peer_id != candidate.expected_consumer_peer_id
        or stream.peer_address != candidate.expected_address
        or stream.identity_verification != "pre_and_post_dial"
    ):
        stream.close()
        raise TailscaleLocalAPIError(
            "dial_identity_mismatch",
            "LocalAPI dial stream identity does not match the candidate contract",
        )
    response: http.client.HTTPResponse | None = None
    try:
        stream.settimeout(float(timeout))
        request_headers = dict(headers)
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        stream.sendall(_overlay_http_request_bytes(candidate, method, request_headers))
        response = http.client.HTTPResponse(stream, method=method)
        response.begin()
        header_size = sum(
            len(name.encode("ascii", errors="replace"))
            + len(value.encode("latin-1", errors="replace"))
            + 4
            for name, value in response.headers.raw_items()
        )
        if header_size > 64 * 1024:
            raise RangeResponseError("provider response headers exceeded their bound")
        return _OpenedProviderResponse(
            response,
            transport_evidence=_candidate_transport_evidence(candidate, stream),
            stream=stream,
        )
    except TailscaleLocalAPIError:
        if response is not None:
            response.close()
        stream.close()
        raise
    except DownloadError:
        if response is not None:
            response.close()
        stream.close()
        raise
    except (OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
        if response is not None:
            response.close()
        stream.close()
        raise _safe_request_error(exc) from None


def _safe_request_error(error: BaseException, *, bytes_completed: int = 0) -> RangeResponseError:
    if isinstance(error, urllib.error.HTTPError):
        return RangeResponseError(
            f"provider returned HTTP {int(error.code)}",
            bytes_completed=bytes_completed,
            retryable=_retryable_http_status(int(error.code)),
        )
    if isinstance(error, TimeoutError):
        return RangeResponseError(
            "provider request timed out",
            bytes_completed=bytes_completed,
            retryable=True,
        )
    retryable = False
    transport_error: BaseException = error
    if isinstance(error, urllib.error.URLError) and isinstance(error.reason, BaseException):
        transport_error = error.reason
    if isinstance(transport_error, ssl.SSLError):
        retryable = False
    elif isinstance(transport_error, (OSError, http.client.IncompleteRead)):
        retryable = True
    return RangeResponseError(
        "provider request failed",
        bytes_completed=bytes_completed,
        retryable=retryable,
    )


def _retryable_http_status(status: int) -> bool:
    return status in {408, 425, 429} or 500 <= status <= 599


def _adaptive_retry_delay(retry_number: int) -> float:
    base = min(
        ADAPTIVE_RANGE_RETRY_MAX_SECONDS,
        ADAPTIVE_RANGE_RETRY_BASE_SECONDS * (2 ** max(retry_number - 1, 0)),
    )
    # Keep workers from re-dialling one DERP relay in lockstep after a stall.
    return base * (1.0 + secrets.randbelow(251) / 1000.0)


def _wait_for_range_retry(
    delay_seconds: float,
    continue_callback: Optional[ContinueCallback],
    *,
    hard_deadline: Optional[float] = None,
) -> None:
    deadline = time.monotonic() + max(delay_seconds, 0.0)
    if hard_deadline is not None:
        deadline = min(deadline, hard_deadline)
    while True:
        if continue_callback:
            continue_callback()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if hard_deadline is not None and time.monotonic() >= hard_deadline:
                raise _range_deadline_error()
            return
        time.sleep(min(remaining, 0.25))


def _range_deadline_error() -> RangeResponseError:
    return RangeResponseError(
        "adaptive range retry deadline exceeded",
        retryable=True,
    )


def _remaining_range_budget(hard_deadline: float) -> float:
    remaining = hard_deadline - time.monotonic()
    if remaining <= 0:
        raise _range_deadline_error()
    return remaining


def _localapi_requests_per_provider() -> int:
    raw = os.environ.get("VPSAGG_LOCALAPI_REQUESTS_PER_PROVIDER", "").strip()
    if not raw:
        return DEFAULT_LOCALAPI_REQUESTS_PER_PROVIDER
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_LOCALAPI_REQUESTS_PER_PROVIDER
    if value < 1 or value > MAX_LOCALAPI_REQUESTS_PER_PROVIDER:
        return DEFAULT_LOCALAPI_REQUESTS_PER_PROVIDER
    return value


def _acquire_request_slot(
    limiter: threading.Semaphore,
    *,
    timeout: float,
    continue_callback: Optional[ContinueCallback],
    hard_deadline: Optional[float] = None,
) -> None:
    poll_seconds = min(max(float(timeout), 0.001), 0.25)
    while True:
        if continue_callback:
            continue_callback()
        if hard_deadline is not None and time.monotonic() >= hard_deadline:
            raise _range_deadline_error()
        wait_seconds = poll_seconds
        if hard_deadline is not None:
            wait_seconds = min(
                wait_seconds,
                max(hard_deadline - time.monotonic(), 0.001),
            )
        if limiter.acquire(timeout=wait_seconds):
            return


def _acquire_provider_slot(
    limiter: threading.Semaphore,
    *,
    continue_callback: Optional[ContinueCallback],
    hard_deadline: Optional[float] = None,
) -> None:
    """Wait for an in-process Provider lane without minting a token early.

    A queued chunk is local scheduler work, not an endpoint timeout. The active
    request holding the lane is itself bounded by its socket/range deadline, so
    wait cooperatively until it releases while still honoring cancellation and
    an adaptive segment's absolute deadline.
    """
    while True:
        if continue_callback:
            continue_callback()
        if hard_deadline is not None and time.monotonic() >= hard_deadline:
            raise _range_deadline_error()
        wait_seconds = 0.25
        if hard_deadline is not None:
            wait_seconds = min(
                wait_seconds,
                max(hard_deadline - time.monotonic(), 0.001),
            )
        if limiter.acquire(timeout=wait_seconds):
            return


def _exception_code(error: BaseException) -> str:
    value = getattr(error, "error_code", None) or getattr(error, "code", None)
    if isinstance(value, str) and value and len(value) <= 64:
        return value
    return type(error).__name__


# A provider publishes every address it holds, including an Overlay IPv6 the
# consumer may have no route to. Probing that candidate costs a full dial and
# timeout on every plan. Remember recent failures briefly so the same dead
# address is not re-dialled each time, while still letting it come back: the
# entry expires, and a provider whose fresh candidates all fail falls through
# to the suppressed ones rather than being left with nothing.
_ENDPOINT_FAILURE_TTL_SECONDS = 300.0
_MAX_ENDPOINT_FAILURE_CACHE_ENTRIES = 4096
_endpoint_failures: dict[tuple[str, int, str], float] = {}
_endpoint_failure_lock = threading.Lock()
_endpoint_failure_condition = threading.Condition(_endpoint_failure_lock)
_endpoint_half_open: set[tuple[str, int, str]] = set()


def _endpoint_failure_key(provider_id: str, candidate: EndpointCandidate) -> tuple[str, int, str]:
    return (provider_id, candidate.candidate_index, candidate.expected_address or candidate.url)


def _endpoint_recently_failed(
    provider_id: str,
    candidate: EndpointCandidate,
    *,
    now: float,
) -> bool:
    key = _endpoint_failure_key(provider_id, candidate)
    with _endpoint_failure_condition:
        expires_at = _endpoint_failures.get(key)
        if expires_at is None:
            return False
        if expires_at <= now:
            _endpoint_failures.pop(key, None)
            _endpoint_half_open.discard(key)
            _endpoint_failure_condition.notify_all()
            return False
        return True


def _record_endpoint_failure(
    provider_id: str,
    candidate: EndpointCandidate,
    *,
    now: float,
) -> None:
    key = _endpoint_failure_key(provider_id, candidate)
    with _endpoint_failure_condition:
        if (
            key not in _endpoint_failures
            and len(_endpoint_failures) >= _MAX_ENDPOINT_FAILURE_CACHE_ENTRIES
        ):
            oldest_key = min(_endpoint_failures, key=_endpoint_failures.get)
            _endpoint_failures.pop(oldest_key, None)
            _endpoint_half_open.discard(oldest_key)
        _endpoint_failures[key] = now + _ENDPOINT_FAILURE_TTL_SECONDS
        _endpoint_half_open.discard(key)
        _endpoint_failure_condition.notify_all()


def _clear_endpoint_failure(provider_id: str, candidate: EndpointCandidate) -> None:
    key = _endpoint_failure_key(provider_id, candidate)
    with _endpoint_failure_condition:
        _endpoint_failures.pop(key, None)
        _endpoint_half_open.discard(key)
        _endpoint_failure_condition.notify_all()


def _release_endpoint_half_open(provider_id: str, candidate: EndpointCandidate) -> None:
    key = _endpoint_failure_key(provider_id, candidate)
    with _endpoint_failure_condition:
        if key in _endpoint_half_open:
            _endpoint_half_open.discard(key)
            _endpoint_failure_condition.notify_all()


def _runtime_endpoint_candidates(
    provider: Provider,
    *,
    now: Optional[float] = None,
    exclude_keys: Optional[set[tuple[str, int, str]]] = None,
) -> tuple[EndpointCandidate, ...]:
    """Return closed-circuit candidates, or one half-open candidate if needed."""
    observed_at = time.monotonic() if now is None else now
    with _endpoint_failure_condition:
        fresh: list[EndpointCandidate] = []
        cooled: list[tuple[float, EndpointCandidate]] = []
        for candidate in provider.endpoint_candidates:
            key = _endpoint_failure_key(provider.provider_id, candidate)
            if exclude_keys and key in exclude_keys:
                continue
            expires_at = _endpoint_failures.get(key)
            if expires_at is None:
                _endpoint_half_open.discard(key)
                fresh.append(candidate)
            else:
                cooled.append((expires_at, candidate))
        if fresh:
            return tuple(fresh)
        if not cooled:
            return ()
        # Never strand a provider whose candidates are all cooling down. One
        # earliest-expiring path is allowed to probe the half-open circuit.
        if any(key[0] == provider.provider_id for key in _endpoint_half_open):
            return ()
        _, candidate = min(
            cooled,
            key=lambda item: (
                item[0] > observed_at,
                item[0],
                item[1].candidate_index,
            ),
        )
        _endpoint_half_open.add(
            _endpoint_failure_key(provider.provider_id, candidate)
        )
        return (candidate,)


def _wait_for_runtime_endpoint_candidates(
    provider: Provider,
    *,
    wait_seconds: float,
    continue_callback: Optional[ContinueCallback],
) -> tuple[EndpointCandidate, ...]:
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    while True:
        candidates = _runtime_endpoint_candidates(provider)
        if candidates:
            return candidates
        if continue_callback:
            continue_callback()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ()
        with _endpoint_failure_condition:
            _endpoint_failure_condition.wait(timeout=min(remaining, 0.25))


def _is_endpoint_liveness_failure(error: BaseException) -> bool:
    if isinstance(error, RangeResponseError):
        return error.retryable
    return (
        isinstance(error, TailscaleLocalAPIError)
        and error.code in _RETRYABLE_LOCALAPI_RANGE_CODES
    )


def reset_endpoint_failure_cache() -> None:
    """Drop remembered endpoint failures; used by tests and worker restarts."""
    with _endpoint_failure_condition:
        _endpoint_failures.clear()
        _endpoint_half_open.clear()
        _endpoint_failure_condition.notify_all()


def download(
    endpoint: str,
    output_path: Path,
    token: Optional[str] = None,
    *,
    headers: Optional[dict[str, str]] = None,
    timeout: int = DEFAULT_TIMEOUT,
    continue_callback: Optional[ContinueCallback] = None,
    candidate: Optional[EndpointCandidate] = None,
    transport_evidence: Optional[dict[str, Any]] = None,
    ca_file: Optional[str] = None,
) -> tuple[int, int]:
    """Compatibility whole-file downloader used by legacy plans."""
    request_headers = {"Accept-Encoding": "identity", **(headers or {})}
    effective_candidate = candidate or _endpoint_candidate(
        {"url": endpoint},
        provider_id="local-compatibility",
        candidate_index=0,
        allow_loopback=True,
    )
    if effective_candidate.url != endpoint:
        raise ValueError("download endpoint does not match its candidate")
    start = time.monotonic()
    if continue_callback:
        continue_callback()
    bytes_written = 0
    try:
        with _open_candidate_request(
            effective_candidate,
            method="GET",
            headers=request_headers,
            token=token,
            timeout=timeout,
            ca_file=ca_file,
        ) as response:
            if transport_evidence is not None:
                transport_evidence.update(response.transport_evidence)
            if getattr(response, "status", response.getcode()) != 200:
                raise RangeResponseError("whole-file provider did not return HTTP 200")
            framing = _validate_provider_response_framing(
                response,
                range_required=False,
            )
            expected_length = framing.content_length
            output_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = _open_private_regular(
                output_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            )
            with os.fdopen(descriptor, "wb") as handle:
                while True:
                    if continue_callback:
                        continue_callback()
                    block = response.read(READ_SIZE)
                    if not block:
                        break
                    handle.write(block)
                    bytes_written += len(block)
                handle.flush()
                os.fsync(handle.fileno())
            if bytes_written != expected_length:
                raise RangeResponseError(
                    f"whole-file response length mismatch: expected {expected_length}, received {bytes_written}",
                    bytes_completed=bytes_written,
                )
    except (urllib.error.URLError, OSError) as exc:
        if isinstance(exc, DownloadError):
            raise
        raise _safe_request_error(exc, bytes_completed=bytes_written) from None
    duration_ms = max(1, int((time.monotonic() - start) * 1000))
    return bytes_written, duration_ms


def _parse_content_range(value: Optional[str], chunk: Chunk, total_bytes: Optional[int]) -> None:
    match = _CONTENT_RANGE_RE.fullmatch((value or "").strip())
    if not match:
        raise RangeResponseError("provider response is missing a valid Content-Range")
    start, end, total = (int(item) for item in match.groups())
    expected_end = chunk.offset + chunk.length - 1
    if start != chunk.offset or end != expected_end or end < start:
        raise RangeResponseError("provider Content-Range does not match the requested chunk")
    if total <= end or (total_bytes is not None and total_bytes > 0 and total != total_bytes):
        raise RangeResponseError("provider Content-Range total does not match the plan")


def _probe_endpoint_candidate(
    provider_id: str,
    candidate: EndpointCandidate,
    *,
    token: Optional[str],
    plan_id: str,
    consumer_id: str,
    chunk: Optional[Chunk],
    total_bytes: Optional[int],
    expected_length: Optional[int],
    range_required: bool,
    timeout: int,
    continue_callback: Optional[ContinueCallback],
    ca_file: Optional[str] = None,
) -> tuple[int, dict[str, Any]]:
    byte_range = None
    if range_required and chunk is not None and chunk.length > 0:
        byte_range = (chunk.offset, chunk.offset + chunk.length - 1)
    headers = _request_headers(
        token=None,
        plan_id=plan_id,
        consumer_id=consumer_id,
        byte_range=byte_range,
    )
    started = time.monotonic()
    try:
        if continue_callback:
            continue_callback()
        with _open_candidate_request(
            candidate,
            method="HEAD",
            headers=headers,
            token=token,
            timeout=timeout,
            ca_file=ca_file,
        ) as response:
            status = getattr(response, "status", response.getcode())
            if byte_range is not None:
                if status != 206:
                    raise RangeResponseError(f"range probe returned HTTP {status}, expected 206")
                framing = _validate_provider_response_framing(
                    response,
                    range_required=True,
                )
                _parse_content_range(framing.content_range, chunk, total_bytes)
                if framing.content_length != chunk.length:
                    raise RangeResponseError("range probe Content-Length does not match the chunk")
            else:
                if status != 200:
                    raise RangeResponseError(f"whole-file probe returned HTTP {status}, expected 200")
                framing = _validate_provider_response_framing(
                    response,
                    range_required=False,
                )
                if expected_length is not None and framing.content_length != expected_length:
                    raise RangeResponseError("whole-file probe Content-Length does not match the plan")
    except (urllib.error.URLError, OSError) as exc:
        if isinstance(exc, DownloadError):
            raise
        raise _safe_request_error(exc) from None
    return (
        max(1, int((time.monotonic() - started) * 1000)),
        response.transport_evidence,
    )


def _validated_endpoint_candidates(
    plan: dict,
    providers: dict[str, Provider],
    *,
    probe_chunk: Optional[Chunk],
    total_bytes: Optional[int],
    expected_length: Optional[int],
    range_required: bool,
    token_resolver: Optional[TokenResolver],
    continue_callback: Optional[ContinueCallback],
    timeout: int,
    ca_file: Optional[str] = None,
) -> tuple[dict[str, Provider], list[dict[str, Any]]]:
    validated: dict[str, Provider] = {}
    evidence: list[dict[str, Any]] = []
    plan_id = str(plan.get("plan_id") or "")
    consumer_id = str(plan.get("consumer_id") or "")
    probe_timeout = min(timeout, 12) if len(providers) > 1 else timeout

    def _validate_one(provider: Provider) -> tuple[Provider, list[dict[str, Any]]]:
        accepted: list[EndpointCandidate] = []
        provider_evidence: list[dict[str, Any]] = []
        now = time.monotonic()
        fresh = [
            candidate
            for candidate in provider.endpoint_candidates
            if not _endpoint_recently_failed(provider.provider_id, candidate, now=now)
        ]
        suppressed = [
            candidate for candidate in provider.endpoint_candidates if candidate not in fresh
        ]
        # Only fall back to recently-failed candidates when nothing else is
        # left, so one bad address never strands a reachable provider.
        for candidate in fresh + suppressed:
            if candidate in suppressed and accepted:
                break
            item: dict[str, Any] = {
                "provider_id": provider.provider_id,
                "candidate_index": candidate.candidate_index,
                "path_type": candidate.path_type,
                "transport_security": candidate.transport_security,
                "result": "rejected",
                "selected": False,
                **_candidate_transport_evidence(candidate),
            }
            # Control-plane lease/token failures are not endpoint evidence.
            # Resolve outside the candidate probe catch so they propagate and
            # never open the data-path circuit.
            token = (
                token_resolver(provider.provider_id)
                if token_resolver
                else token_for_provider(plan, provider.provider_id)
            )
            try:
                if candidate.transport_mode != "tailscale_localapi" and not is_safe_data_endpoint(
                    candidate.url,
                    allow_loopback=provider.provider_id == consumer_id,
                ):
                    raise ValueError("loopback endpoint is not valid for a remote provider")
                latency_ms, transport_evidence = _probe_endpoint_candidate(
                    provider.provider_id,
                    candidate,
                    token=token,
                    plan_id=plan_id,
                    consumer_id=consumer_id,
                    chunk=probe_chunk,
                    total_bytes=total_bytes,
                    expected_length=expected_length,
                    range_required=range_required,
                    timeout=probe_timeout,
                    continue_callback=continue_callback,
                    ca_file=ca_file,
                )
                item.update(
                    {
                        "result": "validated",
                        "latency_ms": latency_ms,
                        **transport_evidence,
                    }
                )
                _clear_endpoint_failure(provider.provider_id, candidate)
                accepted.append(candidate)
            except DownloadInterrupted:
                raise
            except Exception as exc:
                item["error_code"] = _exception_code(exc)
                if _is_endpoint_liveness_failure(exc):
                    _record_endpoint_failure(
                        provider.provider_id,
                        candidate,
                        now=time.monotonic(),
                    )
            provider_evidence.append(item)
        if accepted:
            preferred = accepted[0].candidate_index
            for item in provider_evidence:
                if item["candidate_index"] == preferred:
                    item["selected"] = True
                    break
        return (
            Provider(
                provider_id=provider.provider_id,
                endpoint_candidates=tuple(accepted),
                parallelism_cap=provider.parallelism_cap,
            ),
            provider_evidence,
        )

    provider_list = list(providers.values())
    if len(provider_list) <= 1:
        results = [_validate_one(provider) for provider in provider_list]
    else:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(8, len(provider_list)),
            thread_name_prefix="vpsagg-probe",
        ) as probe_pool:
            results = list(probe_pool.map(_validate_one, provider_list))
    for validated_provider, provider_evidence in results:
        validated[validated_provider.provider_id] = validated_provider
        evidence.extend(provider_evidence)
    return validated, evidence


_FD_IO_LOCKS_GUARD = threading.Lock()
_FD_IO_LOCKS: dict[int, threading.Lock] = {}


def _fd_io_lock(fd: int) -> threading.Lock:
    with _FD_IO_LOCKS_GUARD:
        lock = _FD_IO_LOCKS.get(fd)
        if lock is None:
            lock = threading.Lock()
            _FD_IO_LOCKS[fd] = lock
        return lock


def _pwrite_chunk(fd: int, data: memoryview | bytes, offset: int) -> int:
    if hasattr(os, "pwrite"):
        return os.pwrite(fd, data, offset)
    with _fd_io_lock(fd):
        os.lseek(fd, offset, os.SEEK_SET)
        return os.write(fd, data)


def _pread_chunk(fd: int, length: int, offset: int) -> bytes:
    if hasattr(os, "pread"):
        return os.pread(fd, length, offset)
    with _fd_io_lock(fd):
        os.lseek(fd, offset, os.SEEK_SET)
        return os.read(fd, length)


def _pwrite_all(fd: int, value: bytes, offset: int) -> None:
    view = memoryview(value)
    written = 0
    while written < len(view):
        count = _pwrite_chunk(fd, view[written:], offset + written)
        if count <= 0:
            raise OSError("short write to partial download")
        written += count


def _read_range(fd: int, offset: int, length: int) -> bytes:
    result = bytearray()
    while len(result) < length:
        block = _pread_chunk(fd, length - len(result), offset + len(result))
        if not block:
            break
        result.extend(block)
    return bytes(result)


def _update_digest_from_fd(
    digest: Any,
    fd: int,
    offset: int,
    length: int,
) -> None:
    consumed = 0
    while consumed < length:
        block = _pread_chunk(fd, min(READ_SIZE, length - consumed), offset + consumed)
        if not block:
            raise OSError("partial download prefix ended before its checkpoint")
        digest.update(block)
        consumed += len(block)


def _fetch_range_segment(
    provider: Provider,
    *,
    start: int,
    length: int,
    token: Optional[str],
    plan_id: str,
    consumer_id: str,
    total_bytes: Optional[int],
    timeout: float,
    continue_callback: Optional[ContinueCallback],
    hard_deadline: Optional[float] = None,
    ca_file: Optional[str] = None,
    limit_callback: Optional[Callable[[int], int]] = None,
) -> tuple[bytes, dict[str, Any], float]:
    """Fetch one bounded sub-range without publishing partial bytes locally.

    ``limit_callback`` receives the bytes read so far and returns how many of
    them this segment may keep.  A range split while the segment is in flight
    stops at that point and drops the connection instead of reading the rest.
    """
    if length <= 0:
        raise ValueError("adaptive range segment length must be positive")
    segment = Chunk(
        chunk_id="adaptive-segment",
        ordinal=0,
        offset=start,
        length=length,
        provider_id=provider.provider_id,
        alternate_provider_ids=(),
        sha256=None,
    )
    headers = _request_headers(
        token=None,
        plan_id=plan_id,
        consumer_id=consumer_id,
        byte_range=(start, start + length - 1),
    )
    candidate = provider.endpoint_candidates[0]
    payload = bytearray()
    started = time.monotonic()

    def refresh_request_timeout(
        response: Optional[_OpenedProviderResponse] = None,
    ) -> float:
        if continue_callback:
            continue_callback()
        effective_timeout = max(float(timeout), 0.001)
        if hard_deadline is not None:
            effective_timeout = min(
                effective_timeout,
                _remaining_range_budget(hard_deadline),
            )
        if response is not None:
            response.settimeout(effective_timeout)
        return effective_timeout

    try:
        request_timeout = refresh_request_timeout()
        with _open_candidate_request(
            candidate,
            method="GET",
            headers=headers,
            token=token,
            timeout=request_timeout,
            ca_file=ca_file,
        ) as response:
            refresh_request_timeout(response)
            status = getattr(response, "status", response.getcode())
            if status != 206:
                raise RangeResponseError(
                    f"range provider returned HTTP {status}, expected 206",
                    retryable=_retryable_http_status(int(status)),
                )
            framing = _validate_provider_response_framing(
                response,
                range_required=True,
            )
            _parse_content_range(framing.content_range, segment, total_bytes)
            if framing.content_length != length:
                raise RangeResponseError(
                    "provider Content-Length does not match the adaptive range segment"
                )
            allowed = length
            while len(payload) < length:
                refresh_request_timeout(response)
                block = response.read(min(READ_SIZE, length - len(payload)))
                if hard_deadline is not None:
                    _remaining_range_budget(hard_deadline)
                if not block:
                    break
                payload.extend(block)
                if limit_callback is not None:
                    allowed = min(length, max(0, limit_callback(len(payload))))
                    if len(payload) >= allowed:
                        break
            if allowed < length and len(payload) >= allowed:
                # Cut short by a split.  The unread body keeps this connection
                # out of the keep-alive pool.
                evidence = response.transport_evidence
                del payload[allowed:]
                return bytes(payload), evidence, max(time.monotonic() - started, 0.001)
            if len(payload) != length:
                raise RangeResponseError(
                    f"range response ended early: expected {length}, received {len(payload)}",
                    bytes_completed=len(payload),
                    retryable=True,
                )
            refresh_request_timeout(response)
            if response.read(1):
                raise RangeResponseError(
                    "range response exceeded Content-Length",
                    bytes_completed=len(payload),
                )
            evidence = response.transport_evidence
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if isinstance(exc, DownloadError):
            raise
        raise _safe_request_error(exc, bytes_completed=len(payload)) from None
    return bytes(payload), evidence, max(time.monotonic() - started, 0.001)


def _download_range(
    provider: Provider,
    chunk: Chunk,
    *,
    destination_offset: int,
    fd: int,
    token: Optional[str],
    plan_id: str,
    consumer_id: str,
    total_bytes: Optional[int],
    timeout: float,
    continue_callback: Optional[ContinueCallback] = None,
    token_resolver: Optional[TokenResolver] = None,
    resume_bytes: int = 0,
    range_progress_callback: Optional[RangeProgressCallback] = None,
    provider_limiter: Optional[threading.Semaphore] = None,
    provider_limit: Optional[int] = None,
    request_limiter: Optional[threading.Semaphore] = None,
    request_limit: Optional[int] = None,
    ca_file: Optional[str] = None,
    writer: Optional[Callable[[bytes, int], None]] = None,
    range_end: Optional[Callable[[int], int]] = None,
    max_retries: int = MAX_ADAPTIVE_RANGE_RETRIES,
) -> tuple[int, dict[str, Any]]:
    # A caller racing two attempts for one chunk supplies a writer that refuses
    # bytes once the other attempt has committed the chunk.
    write = writer or (lambda value, offset: _pwrite_all(fd, value, offset))
    # A caller that may split this range supplies ``range_end``: given the
    # bytes received so far, in-flight ones included, it returns where this
    # attempt must now stop.  Only the adaptive path honours it.  A range that
    # stops short skips the chunk hash; the caller checks it once every part
    # of the chunk has landed.
    if chunk.length == 0:
        if chunk.sha256 and hashlib.sha256(b"").hexdigest() != chunk.sha256:
            raise ChunkIntegrityError("empty chunk SHA-256 mismatch")
        return 0, _candidate_transport_evidence(provider.endpoint_candidates[0])
    # Small and compatibility calls keep the original one-request behaviour.
    # Production large-object workers pass a live token resolver, allowing a
    # planner chunk to be renewed in bounded sub-ranges without weakening the
    # provider's hard 60-second capability lifetime.
    adaptive = (
        token_resolver is not None
        and chunk.length > MIN_ADAPTIVE_RANGE_BYTES
    )
    if adaptive:
        candidate = provider.endpoint_candidates[0]
        digest = hashlib.sha256()
        if (
            isinstance(resume_bytes, bool)
            or not isinstance(resume_bytes, int)
            or resume_bytes < 0
            or resume_bytes >= chunk.length
        ):
            raise ValueError("adaptive range resume_bytes is outside the chunk")
        _update_digest_from_fd(
            digest,
            fd,
            destination_offset,
            resume_bytes,
        )
        received = resume_bytes
        initial_segment_bytes = (
            INITIAL_HTTPS_ADAPTIVE_RANGE_BYTES
            if candidate.transport_mode == "https"
            else INITIAL_ADAPTIVE_RANGE_BYTES
        )
        segment_size = min(initial_segment_bytes, chunk.length)
        throughput_ewma: Optional[float] = None
        request_count = 0
        retry_count = 0
        retry_backoff_seconds = 0.0
        transport_evidence = _candidate_transport_evidence(candidate)
        while received < chunk.length:
            range_limit = (
                chunk.length
                if range_end is None
                else min(chunk.length, range_end(received))
            )
            if received >= range_limit:
                break
            chunk_remaining = range_limit - received
            current_size = min(segment_size, chunk_remaining)
            segment_limit = (
                None
                if range_end is None
                else lambda segment_received, base=received: range_end(base + segment_received) - base
            )
            attempt = 0
            segment_deadline = (
                time.monotonic() + MAX_ADAPTIVE_RANGE_RETRY_ELAPSED_SECONDS
            )
            while True:
                if continue_callback:
                    continue_callback()
                _remaining_range_budget(segment_deadline)
                provider_slot_acquired = False
                slot_acquired = False
                try:
                    try:
                        if provider_limiter is not None:
                            _acquire_provider_slot(
                                provider_limiter,
                                continue_callback=continue_callback,
                                hard_deadline=segment_deadline,
                            )
                            provider_slot_acquired = True
                        if request_limiter is not None:
                            _acquire_request_slot(
                                request_limiter,
                                timeout=timeout,
                                continue_callback=continue_callback,
                                hard_deadline=segment_deadline,
                            )
                            slot_acquired = True
                        _remaining_range_budget(segment_deadline)
                        # Resolve the short-lived token only after this request
                        # owns a slot. Recheck the hard deadline because a
                        # control-plane refresh can itself consume time.
                        current_token = token_resolver(provider.provider_id)
                        request_timeout = min(
                            max(float(timeout), 0.001),
                            _remaining_range_budget(segment_deadline),
                        )
                        payload, request_evidence, duration_seconds = _fetch_range_segment(
                            provider,
                            start=chunk.offset + received,
                            length=current_size,
                            token=current_token,
                            plan_id=plan_id,
                            consumer_id=consumer_id,
                            total_bytes=total_bytes,
                            timeout=request_timeout,
                            continue_callback=continue_callback,
                            hard_deadline=segment_deadline,
                            ca_file=ca_file,
                            limit_callback=segment_limit,
                        )
                    finally:
                        if slot_acquired:
                            request_limiter.release()
                        if provider_slot_acquired:
                            provider_limiter.release()
                    request_count += 1
                    transport_evidence = request_evidence
                    break
                except (RangeResponseError, TailscaleLocalAPIError) as exc:
                    request_count += 1
                    retryable = (
                        exc.retryable
                        if isinstance(exc, RangeResponseError)
                        else exc.code in _RETRYABLE_LOCALAPI_RANGE_CODES
                    )
                    if not retryable:
                        # Identity, socket ownership and policy failures remain
                        # fail-closed.  Only bounded transport liveness errors
                        # may be retried.
                        raise
                    if (
                        attempt >= max_retries
                        or time.monotonic() >= segment_deadline
                    ):
                        raise
                    attempt += 1
                    retry_count += 1
                    if current_size > MIN_ADAPTIVE_RANGE_BYTES:
                        current_size = max(
                            MIN_ADAPTIVE_RANGE_BYTES,
                            current_size // 2,
                        )
                    if range_end is not None:
                        chunk_remaining = min(chunk.length, range_end(received)) - received
                        if chunk_remaining <= 0:
                            payload = b""
                            break
                    current_size = min(current_size, chunk_remaining)
                    delay = _adaptive_retry_delay(attempt)
                    retry_backoff_seconds += delay
                    _wait_for_range_retry(
                        delay,
                        continue_callback,
                        hard_deadline=segment_deadline,
                    )
            if not payload:
                # The range was split right behind the bytes already received.
                break
            write(payload, destination_offset + received)
            digest.update(payload)
            received += len(payload)
            if range_progress_callback is not None and received < chunk.length:
                range_progress_callback(received, digest.hexdigest())

            observed_bytes_per_second = len(payload) / duration_seconds
            throughput_ewma = (
                observed_bytes_per_second
                if throughput_ewma is None
                else throughput_ewma * 0.7 + observed_bytes_per_second * 0.3
            )
            desired = int(throughput_ewma * ADAPTIVE_RANGE_TARGET_SECONDS)
            desired = max(
                MIN_ADAPTIVE_RANGE_BYTES,
                min(MAX_ADAPTIVE_RANGE_BYTES, desired),
            )
            # Provider expiry checks and disk I/O are both 64-KiB friendly.
            segment_size = max(
                MIN_ADAPTIVE_RANGE_BYTES,
                desired - (desired % MIN_ADAPTIVE_RANGE_BYTES),
            )
        if received < chunk.length:
            transport_evidence = {**transport_evidence, "range_split_end": received}
        elif chunk.sha256 and digest.hexdigest() != chunk.sha256:
            raise ChunkIntegrityError(
                f"chunk {chunk.chunk_id} SHA-256 mismatch from provider {provider.provider_id}",
                bytes_completed=received,
            )
        transport_evidence = {
            **transport_evidence,
            "adaptive_range_segments": True,
            "range_request_count": request_count,
            "range_retry_count": retry_count,
            "range_retry_backoff_ms": int(retry_backoff_seconds * 1000),
            "range_resume_bytes": resume_bytes,
            "range_segment_min_bytes": MIN_ADAPTIVE_RANGE_BYTES,
            "range_segment_max_bytes": MAX_ADAPTIVE_RANGE_BYTES,
            "range_retry_limit": MAX_ADAPTIVE_RANGE_RETRIES,
            "range_retry_elapsed_limit_seconds": int(
                MAX_ADAPTIVE_RANGE_RETRY_ELAPSED_SECONDS
            ),
        }
        if request_limit is not None:
            transport_evidence["localapi_request_limit"] = request_limit
        if provider_limit is not None:
            transport_evidence["provider_parallelism_cap"] = provider_limit
        return received, transport_evidence

    headers = _request_headers(
        token=None,
        plan_id=plan_id,
        consumer_id=consumer_id,
        byte_range=(chunk.offset, chunk.offset + chunk.length - 1),
    )
    candidate = provider.endpoint_candidates[0]
    received = 0
    digest = hashlib.sha256()
    transport_evidence: dict[str, Any] = _candidate_transport_evidence(candidate)
    provider_slot_acquired = False
    slot_acquired = False
    try:
        if continue_callback:
            continue_callback()
        if provider_limiter is not None:
            _acquire_provider_slot(
                provider_limiter,
                continue_callback=continue_callback,
            )
            provider_slot_acquired = True
        if request_limiter is not None:
            _acquire_request_slot(
                request_limiter,
                timeout=timeout,
                continue_callback=continue_callback,
            )
            slot_acquired = True
        current_token = (
            token_resolver(provider.provider_id)
            if token_resolver is not None
            else token
        )
        with _open_candidate_request(
            candidate,
            method="GET",
            headers=headers,
            token=current_token,
            timeout=timeout,
            ca_file=ca_file,
        ) as response:
            transport_evidence = response.transport_evidence
            status = getattr(response, "status", response.getcode())
            if status != 206:
                raise RangeResponseError(
                    f"range provider returned HTTP {status}, expected 206",
                    retryable=_retryable_http_status(int(status)),
                )
            framing = _validate_provider_response_framing(
                response,
                range_required=True,
            )
            _parse_content_range(framing.content_range, chunk, total_bytes)
            if framing.content_length != chunk.length:
                raise RangeResponseError("provider Content-Length does not match the requested chunk")
            while received < chunk.length:
                if continue_callback:
                    continue_callback()
                block = response.read(min(READ_SIZE, chunk.length - received))
                if not block:
                    break
                write(block, destination_offset + received)
                digest.update(block)
                received += len(block)
            if received != chunk.length:
                raise RangeResponseError(
                    f"range response ended early: expected {chunk.length}, received {received}",
                    bytes_completed=received,
                    retryable=True,
                )
            if response.read(1):
                raise RangeResponseError("range response exceeded Content-Length", bytes_completed=received)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if isinstance(exc, DownloadError):
            raise
        raise _safe_request_error(exc, bytes_completed=received) from None
    finally:
        if slot_acquired:
            request_limiter.release()
        if provider_slot_acquired:
            provider_limiter.release()
    if chunk.sha256 and digest.hexdigest() != chunk.sha256:
        raise ChunkIntegrityError(
            f"chunk {chunk.chunk_id} SHA-256 mismatch from provider {provider.provider_id}",
            bytes_completed=received,
        )
    if request_limit is not None:
        transport_evidence["localapi_request_limit"] = request_limit
    if provider_limit is not None:
        transport_evidence["provider_parallelism_cap"] = provider_limit
    return received, transport_evidence


def _download_direct_chunk(
    provider: Provider,
    chunk: Chunk,
    *,
    fd: int,
    token: Optional[str],
    plan_id: str,
    consumer_id: str,
    timeout: int,
    continue_callback: Optional[ContinueCallback] = None,
    token_resolver: Optional[TokenResolver] = None,
    provider_limiter: Optional[threading.Semaphore] = None,
    provider_limit: Optional[int] = None,
    ca_file: Optional[str] = None,
) -> tuple[int, dict[str, Any]]:
    """Download the planner's one small whole-file chunk with a plain GET."""
    headers = _request_headers(
        token=None,
        plan_id=plan_id,
        consumer_id=consumer_id,
    )
    candidate = provider.endpoint_candidates[0]
    received = 0
    digest = hashlib.sha256()
    transport_evidence: dict[str, Any] = _candidate_transport_evidence(candidate)
    provider_slot_acquired = False
    try:
        if continue_callback:
            continue_callback()
        if provider_limiter is not None:
            _acquire_provider_slot(
                provider_limiter,
                continue_callback=continue_callback,
            )
            provider_slot_acquired = True
        current_token = (
            token_resolver(provider.provider_id)
            if token_resolver is not None
            else token
        )
        with _open_candidate_request(
            candidate,
            method="GET",
            headers=headers,
            token=current_token,
            timeout=timeout,
            ca_file=ca_file,
        ) as response:
            transport_evidence = response.transport_evidence
            status = getattr(response, "status", response.getcode())
            if status != 200:
                raise RangeResponseError(f"direct provider returned HTTP {status}, expected 200")
            framing = _validate_provider_response_framing(
                response,
                range_required=False,
            )
            if framing.content_length != chunk.length:
                raise RangeResponseError("provider Content-Length does not match the whole-file chunk")
            while received < chunk.length:
                if continue_callback:
                    continue_callback()
                block = response.read(min(READ_SIZE, chunk.length - received))
                if not block:
                    break
                _pwrite_all(fd, block, received)
                digest.update(block)
                received += len(block)
            if received != chunk.length:
                raise RangeResponseError(
                    f"direct response ended early: expected {chunk.length}, received {received}",
                    bytes_completed=received,
                )
            if response.read(1):
                raise RangeResponseError("direct response exceeded Content-Length", bytes_completed=received)
    except (urllib.error.URLError, OSError) as exc:
        if isinstance(exc, DownloadError):
            raise
        raise _safe_request_error(exc, bytes_completed=received) from None
    finally:
        if provider_slot_acquired:
            provider_limiter.release()
    if chunk.sha256 and digest.hexdigest() != chunk.sha256:
        raise ChunkIntegrityError(
            f"chunk {chunk.chunk_id} SHA-256 mismatch from provider {provider.provider_id}",
            bytes_completed=received,
        )
    if provider_limit is not None:
        transport_evidence["provider_parallelism_cap"] = provider_limit
    return received, transport_evidence


class _Checkpoint:
    def __init__(
        self,
        part_path: Path,
        fingerprint: str,
        size_bytes: int,
        chunks: list[Chunk],
        *,
        batch_writes: bool = True,
    ):
        self.part_path = part_path
        self.path = part_path.with_name(f"{part_path.name}.checkpoint.json")
        self.fingerprint = fingerprint
        self.size_bytes = size_bytes
        self.chunk_by_key = {chunk.key: chunk for chunk in chunks}
        self.base_offset = min((chunk.offset for chunk in chunks), default=0)
        self.completed: set[str] = set()
        self.providers: dict[str, str] = {}
        self.partial: dict[str, tuple[int, str]] = {}
        self.pending: set[str] = set()
        self.pending_bytes = 0
        self.partial_dirty = False
        # Completed keys whose bytes and snapshot are now durable and have not
        # been handed to the caller by drain_durable().
        self.durable_unreported: list[str] = []
        self.last_flush = time.monotonic()
        self.batch_writes = batch_writes
        self.lock = threading.Lock()
        self.fd = -1

    def open(self) -> None:
        self.part_path.parent.mkdir(parents=True, exist_ok=True)
        restored = self._load()
        self.fd = _open_private_regular(
            self.part_path,
            os.O_RDWR | os.O_CREAT,
        )
        if not restored or os.fstat(self.fd).st_size != self.size_bytes:
            self.completed.clear()
            self.providers.clear()
            self.partial.clear()
            os.ftruncate(self.fd, self.size_bytes)
            self._write()
            return
        self._discard_invalid_checkpoint_entries()

    def close(self, *, flush: bool = True) -> None:
        with self.lock:
            if self.fd < 0:
                return
            try:
                if flush:
                    self._flush_locked()
            finally:
                os.close(self.fd)
                self.fd = -1

    def _load(self) -> bool:
        if not self.path.exists() or not self.part_path.exists():
            return False
        descriptor = -1
        try:
            descriptor = _open_private_regular(self.path, os.O_RDONLY)
            if os.fstat(descriptor).st_size > MAX_CHECKPOINT_BYTES:
                os.close(descriptor)
                descriptor = -1
                return False
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                descriptor = -1
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            return False
        if (
            not isinstance(payload, dict)
            or payload.get("version") != CHECKPOINT_VERSION
            or payload.get("fingerprint") != self.fingerprint
            or payload.get("size_bytes") != self.size_bytes
            or not isinstance(payload.get("completed"), list)
            or not isinstance(payload.get("providers"), dict)
            or not isinstance(payload.get("partial", {}), dict)
        ):
            return False
        self.completed = {str(key) for key in payload["completed"] if str(key) in self.chunk_by_key}
        self.providers = {
            key: str(payload["providers"].get(key) or "")
            for key in self.completed
        }
        for key, provider_id in self.providers.items():
            chunk = self.chunk_by_key[key]
            if provider_id not in {chunk.provider_id, *chunk.alternate_provider_ids}:
                return False
        partial: dict[str, tuple[int, str]] = {}
        for raw_key, raw_value in payload.get("partial", {}).items():
            key = str(raw_key)
            if (
                key not in self.chunk_by_key
                or key in self.completed
                or not isinstance(raw_value, dict)
            ):
                return False
            chunk = self.chunk_by_key[key]
            byte_count = raw_value.get("bytes")
            digest = raw_value.get("sha256")
            if (
                isinstance(byte_count, bool)
                or not isinstance(byte_count, int)
                or byte_count <= 0
                or byte_count >= chunk.length
                or not isinstance(digest, str)
                or len(digest) != 64
                or digest != digest.lower()
                or any(character not in "0123456789abcdef" for character in digest)
            ):
                return False
            partial[key] = (byte_count, digest)
        self.partial = partial
        self.pending.clear()
        self.pending_bytes = 0
        return True

    def _discard_invalid_checkpoint_entries(self) -> None:
        invalid: set[str] = set()
        for key in self.completed:
            chunk = self.chunk_by_key[key]
            if not chunk.sha256:
                # Length alone cannot prove that persisted bytes survived a
                # crash or local tampering.  Re-fetch un-hashed chunks instead
                # of treating an unverified checkpoint as completed.
                invalid.add(key)
                continue
            relative_offset = chunk.offset - self.base_offset
            data = _read_range(self.fd, relative_offset, chunk.length)
            if len(data) != chunk.length or hashlib.sha256(data).hexdigest() != chunk.sha256:
                invalid.add(key)
        if invalid:
            self.completed.difference_update(invalid)
            for key in invalid:
                self.providers.pop(key, None)
        invalid_partial: set[str] = set()
        for key, (byte_count, expected_digest) in self.partial.items():
            chunk = self.chunk_by_key[key]
            digest = hashlib.sha256()
            try:
                _update_digest_from_fd(
                    digest,
                    self.fd,
                    chunk.offset - self.base_offset,
                    byte_count,
                )
            except OSError:
                invalid_partial.add(key)
                continue
            if digest.hexdigest() != expected_digest:
                invalid_partial.add(key)
        for key in invalid_partial:
            self.partial.pop(key, None)
        if invalid or invalid_partial:
            self._write()

    def partial_bytes(self, chunk: Chunk) -> int:
        with self.lock:
            value = self.partial.get(chunk.key)
            return value[0] if value is not None else 0

    def mark_partial(self, chunk: Chunk, bytes_completed: int, digest: str) -> None:
        if (
            isinstance(bytes_completed, bool)
            or not isinstance(bytes_completed, int)
            or bytes_completed <= 0
            or bytes_completed >= chunk.length
            or not isinstance(digest, str)
            or len(digest) != 64
            or digest != digest.lower()
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            raise ValueError("partial checkpoint prefix is invalid")
        with self.lock:
            if chunk.key in self.completed:
                return
            previous = self.partial.get(chunk.key)
            if previous is not None:
                if bytes_completed < previous[0]:
                    raise ValueError("partial checkpoint progress cannot move backwards")
                if bytes_completed == previous[0]:
                    if digest != previous[1]:
                        raise ValueError("partial checkpoint digest changed without progress")
                    return
            # Publish only a fully received range prefix. When batch_writes is
            # enabled, coalesce partial updates into the periodic checkpoint
            # flush (which still calls os.fsync(self.fd) BEFORE writing JSON)
            # to avoid hundreds of serialized HDD fsync barriers per file.
            self.partial[chunk.key] = (bytes_completed, digest)
            if self.batch_writes:
                self.partial_dirty = True
                if time.monotonic() - self.last_flush >= CHECKPOINT_FLUSH_SECONDS:
                    self._flush_locked()
            else:
                os.fsync(self.fd)
                self._write()
                self._pending_became_durable_locked()

    def clear_partial(self, chunk: Chunk) -> None:
        with self.lock:
            if self.partial.pop(chunk.key, None) is not None:
                if self.pending:
                    os.fsync(self.fd)
                self._write()
                self._pending_became_durable_locked()

    def mark_completed(self, chunk: Chunk, provider_id: str) -> None:
        with self.lock:
            if chunk.key in self.completed:
                return
            self.partial.pop(chunk.key, None)
            self.completed.add(chunk.key)
            self.providers[chunk.key] = provider_id
            self.pending.add(chunk.key)
            self.pending_bytes += chunk.length
            durable_count = len(self.completed) - len(self.pending)
            if (
                not self.batch_writes
                or durable_count == 0
                or len(self.pending) >= CHECKPOINT_FLUSH_CHUNKS
                or self.pending_bytes >= CHECKPOINT_FLUSH_BYTES
                or time.monotonic() - self.last_flush >= CHECKPOINT_FLUSH_SECONDS
            ):
                self._flush_locked()

    def flush_if_due(self) -> None:
        """Persist a batched window that has waited CHECKPOINT_FLUSH_SECONDS."""
        with self.lock:
            if (
                self.fd >= 0
                and (self.pending or self.partial_dirty)
                and time.monotonic() - self.last_flush >= CHECKPOINT_FLUSH_SECONDS
            ):
                self._flush_locked()

    def drain_durable(self) -> list[str]:
        """Return, once, each completed key that a snapshot has made durable."""
        with self.lock:
            keys = self.durable_unreported
            self.durable_unreported = []
            return keys

    def _flush_locked(self) -> None:
        if not self.pending and not self.partial_dirty:
            return
        # pwrite completion is not crash durability.  Persist all range bytes
        # before the atomic JSON snapshot can advertise any of them as done.
        os.fsync(self.fd)
        self._write()
        self.partial_dirty = False
        self._pending_became_durable_locked()

    def _pending_became_durable_locked(self) -> None:
        # Every caller has fsynced the data file and atomically written a
        # snapshot that lists all completed keys, pending ones included.
        self.durable_unreported.extend(sorted(self.pending))
        self.pending.clear()
        self.pending_bytes = 0
        self.last_flush = time.monotonic()

    def _write(self) -> None:
        payload = {
            "version": CHECKPOINT_VERSION,
            "fingerprint": self.fingerprint,
            "size_bytes": self.size_bytes,
            "completed": sorted(self.completed),
            "providers": {
                key: self.providers[key]
                for key in sorted(self.completed)
            },
            "partial": {
                key: {"bytes": self.partial[key][0], "sha256": self.partial[key][1]}
                for key in sorted(self.partial)
            },
        }
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=self.path.parent,
        )
        temporary = Path(temporary_name)
        try:
            _chmod_private(descriptor, 0o600)
            owned_descriptor = descriptor
            descriptor = -1
            with os.fdopen(owned_descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        _fsync_directory(self.path.parent)

    def finish(self, output_path: Path) -> None:
        self.close()
        os.replace(self.part_path, output_path)
        _fsync_directory(output_path.parent)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        _fsync_directory(output_path.parent)

    def discard(self) -> None:
        self.close(flush=False)
        for path in (self.part_path, self.path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass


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


def _plan_fingerprint(plan: dict, chunks: list[Chunk], requested_offset: int, requested_length: int) -> str:
    payload = {
        "plan_id": str(plan.get("plan_id") or ""),
        "content_hash": normalize_hash(plan.get("content_hash") or ""),
        "requested_offset": requested_offset,
        "requested_length": requested_length,
        "chunks": [
            [chunk.chunk_id, chunk.ordinal, chunk.offset, chunk.length, chunk.sha256]
            for chunk in chunks
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _notify(callback: Optional[ProgressCallback], event: dict[str, Any]) -> None:
    if not callback:
        return
    try:
        callback(event)
    except Exception as exc:
        raise ProgressCallbackError(str(exc)) from exc


def _chunk_event(
    chunk: Chunk,
    status: str,
    bytes_completed: int,
    *,
    provider_id: Optional[str] = None,
    error: Optional[BaseException] = None,
    resumed: bool = False,
    endpoint: Optional[EndpointCandidate] = None,
    attempt_scope: str = "chunk",
    attempt_id: str,
) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "ordinal": chunk.ordinal,
        "provider_id": provider_id or chunk.provider_id,
        "bytes_completed": bytes_completed,
        "status": status,
        "attempt_scope": attempt_scope,
        "attempt_id": attempt_id,
        "error_code": _exception_code(error) if error else None,
        "error_message": str(error) if error else None,
        "resumed": resumed,
        "endpoint_path_type": endpoint.path_type if endpoint else None,
        "endpoint_candidate_index": endpoint.candidate_index if endpoint else None,
    }


_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_output_filename(raw_name: Any) -> Optional[str]:
    if not isinstance(raw_name, str):
        return None
    base = raw_name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not base or base in {".", ".."}:
        return None
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", base).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return None
    stem, dot, ext = cleaned.partition(".")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{stem}{dot}{ext}"
    if len(cleaned) > 200:
        suffix = Path(cleaned).suffix[:32]
        cleaned = f"{cleaned[: 200 - len(suffix)]}{suffix}"
    return cleaned


def _deduplicate_output_path(root: Path, filename: str) -> Path:
    candidate = (root / filename).resolve()
    candidate.relative_to(root)
    if not candidate.exists():
        return candidate
    suffix = Path(filename).suffix
    stem = filename[: len(filename) - len(suffix)] if suffix else filename
    for index in range(1, 10000):
        next_candidate = (root / f"{stem} ({index}){suffix}").resolve()
        next_candidate.relative_to(root)
        if not next_candidate.exists():
            return next_candidate
    raise ValueError("too many colliding filenames in output directory")


def _output_path(
    plan: dict,
    output_dir: Path,
    content_hash: str,
    *,
    full_file: bool,
    requested_offset: Optional[int] = None,
    requested_length: Optional[int] = None,
) -> Path:
    root = output_dir.resolve()
    preserve_filename = (
        os.environ.get("VPSAGG_PRESERVE_FILENAME", "0").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    safe_name = sanitize_output_filename(plan.get("file_name")) if full_file and preserve_filename else None
    if safe_name:
        return _deduplicate_output_path(root, safe_name)
    name = content_hash.replace(":", "_")
    if not full_file:
        offset = int(requested_offset if requested_offset is not None else plan.get("requested_offset") or 0)
        length = int(requested_length if requested_length is not None else plan.get("requested_length") or 0)
        name = f"{name}.{offset}-{offset + length}"
    output_path = (root / name).resolve()
    try:
        output_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("download output path escapes the configured output directory") from exc
    return output_path


def _part_path(output_path: Path, plan: dict, *, resumable: bool) -> Path:
    plan_id = str(plan.get("plan_id") or "").strip()
    if not plan_id:
        if resumable:
            raise ValueError("resumable download plans require plan_id")
        # Legacy plans have no checkpoint to recover.  Give each execution a
        # private staging name so two manual downloads cannot truncate each
        # other's temporary file before the final content-addressed replace.
        plan_id = f"legacy:{os.getpid()}:{threading.get_ident()}:{time.monotonic_ns()}"
    suffix = hashlib.sha256(plan_id.encode("utf-8")).hexdigest()[:16]
    return output_path.with_name(f"{output_path.name}.{suffix}.part")


def _dynamic_chunk_scheduling_enabled(plan: dict) -> bool:
    """Steal and hedge only when the control plane accepts any planned Provider.

    Older control planes reject a completion from a Provider other than the
    chunk's current assignee, so they keep the static planned order.
    """
    if plan.get("chunk_reassignment") is not True:
        return False
    value = os.environ.get("VPSAGG_DYNAMIC_CHUNK_SCHEDULING", "").strip().lower()
    return value not in {"0", "false", "no", "off"}


class _ProviderLanes:
    """Chunk-attempt lanes per Provider for dynamic chunk scheduling.

    A lane is held for a whole chunk attempt, so a Provider never runs more
    chunks than its plan allocation.  A chunk goes to its planned Provider when
    that Provider has a free lane; otherwise the fastest free Provider takes it.
    A Provider that keeps failing is used only when nothing else can take the
    chunk.
    """

    def __init__(self, providers: dict[str, Provider]) -> None:
        self._condition = threading.Condition()
        self._caps = {
            provider_id: max(1, provider.parallelism_cap)
            for provider_id, provider in providers.items()
        }
        self._active = dict.fromkeys(providers, 0)
        self._failures = dict.fromkeys(providers, 0)
        self._rates: dict[str, float] = {}
        self._durations: collections.deque[float] = collections.deque(maxlen=256)

    def _choose_locked(
        self,
        order: list[str],
        exclude: set[str],
        *,
        prefer_planned: bool,
    ) -> tuple[bool, Optional[str]]:
        usable = [
            provider_id
            for provider_id in order
            if provider_id in self._caps and provider_id not in exclude
        ]
        if not usable:
            return False, None
        healthy = [
            provider_id
            for provider_id in usable
            if self._failures[provider_id] < PROVIDER_BENCH_FAILURES
        ]
        free = [
            provider_id
            for provider_id in (healthy or usable)
            if self._active[provider_id] < self._caps[provider_id]
        ]
        if not free:
            return True, None
        if prefer_planned and free[0] == order[0]:
            planned = free[0]
            planned_rate = self._rates.get(planned)
            if planned_rate is None:
                return True, planned
            best = max(free, key=lambda item: self._rates.get(item, math.inf))
            best_rate = self._rates.get(best)
            # Only let a much faster healthy rival steal from the planned provider;
            # prevents slow nodes from getting pinned late in a multi-node transfer.
            if best == planned or (best_rate is not None and best_rate < planned_rate * 2.0):
                return True, planned
            return True, best
        # Unmeasured Providers sort first so each one gets observed early.
        return True, max(free, key=lambda item: self._rates.get(item, math.inf))

    def acquire(
        self,
        order: list[str],
        *,
        exclude: set[str],
        continue_callback: ContinueCallback,
    ) -> Optional[str]:
        """Wait for a lane on a usable Provider; None when none is left."""
        while True:
            continue_callback()
            with self._condition:
                possible, choice = self._choose_locked(order, exclude, prefer_planned=True)
                if not possible:
                    return None
                if choice is not None:
                    self._active[choice] += 1
                    return choice
                self._condition.wait(SCHEDULER_POLL_SECONDS)

    def try_acquire_hedge(self, order: list[str], *, exclude: set[str]) -> Optional[str]:
        with self._condition:
            healthy_order = [
                provider_id
                for provider_id in order
                if self._failures.get(provider_id, PROVIDER_BENCH_FAILURES)
                < PROVIDER_BENCH_FAILURES
            ]
            _, choice = self._choose_locked(healthy_order, exclude, prefer_planned=False)
            if choice is not None:
                self._active[choice] += 1
            return choice

    def release(self, provider_id: str) -> None:
        with self._condition:
            self._active[provider_id] -= 1
            self._condition.notify_all()

    def record_success(
        self,
        provider_id: str,
        byte_count: int,
        seconds: float,
        *,
        whole_chunk: bool = True,
    ) -> None:
        seconds = max(seconds, 0.001)
        with self._condition:
            self._failures[provider_id] = 0
            rate = byte_count / seconds
            previous = self._rates.get(provider_id)
            self._rates[provider_id] = rate if previous is None else previous * 0.5 + rate * 0.5
            if whole_chunk:
                # Split ranges are shorter than chunks and would pull the
                # hedge threshold down.
                self._durations.append(seconds)

    def rate(self, provider_id: str) -> Optional[float]:
        """Bytes per second of one lane on this Provider, once measured."""
        with self._condition:
            return self._rates.get(provider_id)

    def rates_mbps(self) -> dict[str, float]:
        with self._condition:
            return {
                provider_id: round((bytes_per_sec * 8.0) / 1_000_000.0, 3)
                for provider_id, bytes_per_sec in self._rates.items()
                if bytes_per_sec > 0
            }

    def record_failure(self, provider_id: str) -> None:
        with self._condition:
            self._failures[provider_id] += 1

    def hedge_after_seconds(self) -> Optional[float]:
        with self._condition:
            if not self._durations:
                return None
            typical = statistics.median(self._durations)
        return max(HEDGE_MIN_ELAPSED_SECONDS, typical * HEDGE_MEDIAN_FACTOR)


@dataclass(eq=False)
class _RangeWork:
    """One contiguous part of a chunk and the attempt downloading it.

    Offsets are relative to the chunk.  ``position`` is how far the attempt
    has read, in-flight bytes included; a split moves ``end`` back to a point
    ahead of it and hands the rest to a new ``_RangeWork``.
    """

    start: int
    end: int
    position: int
    provider_id: Optional[str] = None
    state: str = "active"  # active | claimed | orphan | done
    adaptive: bool = False
    started: float = 0.0
    started_position: int = 0

    def begin(self, provider_id: str) -> None:
        self.provider_id = provider_id
        self.state = "active"
        # The attempt reports its real position (a resumed prefix included)
        # before its first request; until then it is not offered for splitting.
        self.adaptive = False
        self.position = self.start
        self.started = time.monotonic()
        self.started_position = self.position

    def observed_rate(self, now: float) -> Optional[float]:
        elapsed = now - self.started
        received = self.position - self.started_position
        if elapsed < 1.0 or received <= 0:
            return None
        return received / elapsed


def _split_point(
    work: _RangeWork,
    incumbent_rate: Optional[float],
    helper_rate: Optional[float],
) -> Optional[int]:
    """Where to cut ``work`` so both sides should finish together.

    The incumbent keeps a share of what it has not read yet in proportion to
    its speed; a stalled incumbent keeps only the minimum.
    """
    lowest = work.position + MIN_SPLIT_BYTES
    lowest += -lowest % SPLIT_ALIGN_BYTES
    highest = work.end - MIN_SPLIT_BYTES
    highest -= highest % SPLIT_ALIGN_BYTES
    if lowest > highest:
        return None
    if incumbent_rate and helper_rate:
        keep = incumbent_rate / (incumbent_rate + helper_rate)
    else:
        keep = 0.5
    point = work.position + int((work.end - work.position) * keep)
    point -= point % SPLIT_ALIGN_BYTES
    return min(max(point, lowest), highest)


@dataclass
class _ChunkSlot:
    """Race state shared by every attempt on one chunk.

    Only the attempt that sets ``completed`` under ``lock`` commits the chunk.
    The primary attempt and split ranges write the shared part file through a
    guard that checks the flag; a hedge downloads into its own scratch file
    first.  ``ranges`` is empty until the chunk is first split.
    """

    lock: threading.Lock = field(default_factory=threading.Lock)
    completed: bool = False
    provider_id: Optional[str] = None
    started: Optional[float] = None
    hedge_provider_id: Optional[str] = None
    hedge_excluded: set[str] = field(default_factory=set)
    primary: Optional[_RangeWork] = None
    ranges: list[_RangeWork] = field(default_factory=list)
    split_disabled: bool = False
    split_excluded: set[str] = field(default_factory=set)
    changed: threading.Condition = field(init=False)

    def __post_init__(self) -> None:
        self.changed = threading.Condition(self.lock)


@dataclass(frozen=True)
class _ChunkOutcome:
    chunk: Chunk
    status: str  # completed | superseded | hedge_failed | range_done | range_failed
    provider_id: Optional[str] = None
    candidate: Optional[EndpointCandidate] = None
    request_evidence: Optional[dict[str, Any]] = None
    resumed: bool = False
    hedged: bool = False
    split_ranges: int = 0


def _open_hedge_file(part_path: Path, length: int) -> tuple[int, Optional[Path]]:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{part_path.name}.hedge-",
        dir=part_path.parent,
    )
    scratch_path = Path(name)
    try:
        _chmod_private(descriptor, 0o600)
        os.ftruncate(descriptor, length)
    except BaseException:
        os.close(descriptor)
        scratch_path.unlink(missing_ok=True)
        raise
    if os.name == "posix":
        # The scratch bytes live only as long as the descriptor on POSIX.
        scratch_path.unlink(missing_ok=True)
        return descriptor, None
    return descriptor, scratch_path


def _copy_fd_range(source: int, destination: int, destination_offset: int, length: int) -> None:
    copied = 0
    while copied < length:
        block = _pread_chunk(source, min(READ_SIZE, length - copied), copied)
        if not block:
            raise OSError("hedge scratch file ended early")
        _pwrite_all(destination, block, destination_offset + copied)
        copied += len(block)


def _download_chunked_plan(
    plan: dict,
    output_dir: Path,
    *,
    progress_callback: Optional[ProgressCallback],
    token_resolver: Optional[TokenResolver],
    continue_callback: Optional[ContinueCallback],
    timeout: int,
    ca_file: Optional[str] = None,
    batch_progress_callback: Optional[Callable[[list[dict[str, Any]]], None]] = None,
) -> dict[str, Any]:
    providers = _providers(plan)
    plan_id = str(plan.get("plan_id") or "").strip()
    if (
        not plan_id
        or len(plan_id) > MAX_RESOURCE_ID_LENGTH
        or not str(plan.get("consumer_id") or "").strip()
    ):
        raise ValueError("chunked download plans require plan_id and consumer_id")
    chunks = _chunks(plan, providers)
    if not chunks:
        raise ValueError("chunked download plan has no chunks")
    requested_offset = int(plan.get("requested_offset") if plan.get("requested_offset") is not None else chunks[0].offset)
    requested_length = sum(chunk.length for chunk in chunks)
    total_value = plan.get("total_bytes")
    total_bytes = int(total_value) if total_value is not None else None
    if total_bytes is not None and total_bytes < requested_offset + requested_length:
        raise ValueError("download plan requested range exceeds total_bytes")
    full_file = total_bytes is not None and requested_offset == 0 and requested_length == total_bytes
    if not full_file and any(chunk.length > 0 and chunk.sha256 is None for chunk in chunks):
        raise ValueError(
            "every non-empty partial range chunk requires an authoritative sha256"
        )
    direct_whole_file = (
        str(plan.get("strategy") or "") == "single_provider"
        and full_file
        and len(chunks) == 1
        and chunks[0].offset == 0
        and chunks[0].length == requested_length
    )
    content_hash = _plan_content_hash(plan)
    output_path = _output_path(
        plan,
        output_dir,
        content_hash,
        full_file=full_file,
        requested_offset=requested_offset,
        requested_length=requested_length,
    )
    part_path = _part_path(output_path, plan, resumable=True)
    checkpoint = _Checkpoint(
        part_path,
        _plan_fingerprint(plan, chunks, requested_offset, requested_length),
        requested_length,
        chunks,
        # Full-object progress is deliberately reported only after the final
        # hash, so a bounded durability window cannot get ahead of server
        # state. Partial-range completions are reported immediately and must
        # therefore remain durable chunk-by-chunk for replay compatibility.
        batch_writes=full_file,
    )
    checkpoint.open()
    start = time.monotonic()
    provider_used: dict[str, str] = {}
    endpoint_used: dict[str, dict[str, Any]] = {}
    resumed_count = 0
    deferred_events: dict[str, dict[str, Any]] = {}
    reported_chunk_ids: set[str] = set()
    deferred_lock = threading.Lock()
    endpoint_failovers: list[dict[str, Any]] = []
    endpoint_failover_lock = threading.Lock()
    providers_failed: set[str] = set()
    provider_failure_lock = threading.Lock()
    abort_event = threading.Event()
    planned_providers = providers
    provider_request_limiters = {
        provider_id: threading.BoundedSemaphore(provider.parallelism_cap)
        for provider_id, provider in providers.items()
    }
    localapi_request_limit = _localapi_requests_per_provider()
    localapi_request_limiters = {
        provider_id: threading.BoundedSemaphore(localapi_request_limit)
        for provider_id in providers
    }
    chunk_by_key = {chunk.key: chunk for chunk in chunks}
    slots = {chunk.key: _ChunkSlot() for chunk in chunks}
    server_accepts_reassignment = plan.get("chunk_reassignment") is True
    dynamic = (
        _dynamic_chunk_scheduling_enabled(plan)
        and not direct_whole_file
        and len(providers) > 1
    )
    # A hash-verified chunk is final on its own, so once its bytes are durable
    # the control plane may show it at once.  Unhashed chunks still wait for
    # the whole-object hash.
    realtime_progress = full_file and server_accepts_reassignment
    lanes = _ProviderLanes(providers)
    # Splitting needs the adaptive range path, which only a live token
    # resolver enables.
    splitting = dynamic and token_resolver is not None
    scheduler_stats = {
        "reassigned_chunks": 0,
        "hedges_started": 0,
        "hedges_won": 0,
        "splits": 0,
        "split_bytes": 0,
        "split_hash_retries": 0,
    }
    scheduler_stats_lock = threading.Lock()
    # Attempts holding a share of the plan's parallelism: a primary until its
    # own range has landed, and every hedge or split range.  A primary waiting
    # for its split ranges does not count.
    busy_count = 0
    busy_lock = threading.Lock()

    def adjust_busy(delta: int) -> None:
        nonlocal busy_count
        with busy_lock:
            busy_count += delta

    def idle_workers() -> int:
        with busy_lock:
            return parallelism - busy_count

    def ensure_running() -> None:
        if abort_event.is_set():
            raise DownloadInterrupted("download was stopped")
        if not continue_callback:
            return
        try:
            continue_callback()
        except DownloadInterrupted:
            raise
        except Exception as exc:
            raise DownloadInterrupted(str(exc)) from exc

    try:
        providers, endpoint_evidence = _validated_endpoint_candidates(
            plan,
            providers,
            probe_chunk=chunks[0],
            total_bytes=total_bytes,
            expected_length=requested_length if direct_whole_file else None,
            range_required=not direct_whole_file,
            token_resolver=token_resolver,
            continue_callback=ensure_running,
            timeout=timeout,
            ca_file=ca_file,
        )
    except Exception:
        checkpoint.close()
        raise

    def report_durable_completions() -> None:
        if not realtime_progress:
            return
        keys = checkpoint.drain_durable()
        if not keys:
            return
        ready: list[dict[str, Any]] = []
        with deferred_lock:
            for key in keys:
                chunk = chunk_by_key[key]
                event = deferred_events.get(chunk.chunk_id)
                if (
                    not chunk.sha256
                    or event is None
                    or chunk.chunk_id in reported_chunk_ids
                ):
                    continue
                reported_chunk_ids.add(chunk.chunk_id)
                ready.append(event)
        ordered = sorted(ready, key=lambda item: item["ordinal"])
        if not ordered:
            return
        if batch_progress_callback is not None:
            try:
                batch_progress_callback(ordered)
                return
            except Exception as exc:
                raise ProgressCallbackError("progress callback failed") from exc
        for event in ordered:
            _notify(progress_callback, event)

    def scheduling_order(chunk: Chunk) -> list[str]:
        return [
            provider.provider_id
            for provider in _provider_order(chunk, planned_providers)
            if providers.get(provider.provider_id) is not None
            and providers[provider.provider_id].endpoint_candidates
        ]

    def commit_chunk(
        chunk: Chunk,
        slot: _ChunkSlot,
        provider_id: str,
        candidate: EndpointCandidate,
        attempt_id: str,
        *,
        scratch_fd: Optional[int] = None,
    ) -> bool:
        event = _chunk_event(
            chunk,
            "completed",
            chunk.length,
            provider_id=provider_id,
            endpoint=candidate,
            attempt_id=attempt_id,
        )
        with slot.lock:
            if slot.completed:
                return False
            if scratch_fd is not None:
                _copy_fd_range(
                    scratch_fd,
                    checkpoint.fd,
                    chunk.offset - requested_offset,
                    chunk.length,
                )
            slot.completed = True
            slot.changed.notify_all()
            if full_file:
                # Record the event before the checkpoint can make the chunk
                # durable, so whichever thread drains it finds the event.
                with deferred_lock:
                    deferred_events[chunk.chunk_id] = event
            checkpoint.mark_completed(chunk, provider_id)
        if full_file:
            report_durable_completions()
        else:
            _notify(progress_callback, event)
        return True

    def range_end_callback(slot: _ChunkSlot, work: _RangeWork) -> Callable[[int], int]:
        """Report an attempt's position and return its end, both relative to
        where the attempt started reading (``work.start``)."""
        base = work.start

        def range_end(received: int) -> int:
            with slot.lock:
                if slot.completed:
                    raise _AttemptSuperseded("chunk was completed by another attempt")
                work.position = base + received
                if not work.adaptive:
                    # The first report carries any resumed prefix; measure the
                    # rate from here.
                    work.adaptive = True
                    work.started = time.monotonic()
                    work.started_position = work.position
                return work.end - base

        return range_end

    def try_provider(
        chunk: Chunk,
        slot: _ChunkSlot,
        provider_id: str,
        *,
        scratch_fd: Optional[int] = None,
        piece: Optional[_RangeWork] = None,
    ) -> tuple[EndpointCandidate, dict[str, Any], str]:
        """Download one chunk from one Provider, trying each of its endpoints.

        A hedge (``scratch_fd`` set) writes only to its own scratch file.  A
        split range (``piece`` set) writes its part of the chunk in place.
        Both are helpers: they never report failures to the control plane,
        which hears about the chunk from its primary attempt.
        """
        hedge = scratch_fd is not None or piece is not None
        attempt_id = f"att_{secrets.token_hex(16)}"

        def report(event: dict[str, Any]) -> None:
            if not hedge:
                _notify(progress_callback, event)

        def attempt_running() -> None:
            ensure_running()
            if slot.completed:
                raise _AttemptSuperseded(f"chunk {chunk.chunk_id} was completed by another attempt")

        def guarded_write(value: bytes, offset: int) -> None:
            with slot.lock:
                if slot.completed:
                    raise _AttemptSuperseded(f"chunk {chunk.chunk_id} was completed by another attempt")
                _pwrite_all(checkpoint.fd, value, offset)

        def guarded_partial(bytes_completed: int, digest: str) -> None:
            with slot.lock:
                if slot.completed:
                    raise _AttemptSuperseded(f"chunk {chunk.chunk_id} was completed by another attempt")
                checkpoint.mark_partial(chunk, bytes_completed, digest)

        provider = providers.get(provider_id)
        if provider is None or not provider.endpoint_candidates:
            provider_error = DownloadError(f"provider {provider_id} has no validated endpoint")
            report(
                _chunk_event(
                    chunk,
                    "failed",
                    0,
                    provider_id=provider_id,
                    error=provider_error,
                    attempt_scope="provider",
                    attempt_id=attempt_id,
                )
            )
            if not hedge:
                with provider_failure_lock:
                    providers_failed.add(provider_id)
            raise _ProviderAttemptFailed(provider_error)
        candidate_queue = list(
            _wait_for_runtime_endpoint_candidates(
                provider,
                wait_seconds=min(max(float(timeout), 0.0), 5.0),
                continue_callback=attempt_running,
            )
        )
        provider_error: Optional[BaseException] = None
        if not candidate_queue:
            provider_error = DownloadError(
                f"provider {provider.provider_id} endpoint half-open probe is busy"
            )
        attempted_candidate_keys: set[tuple[str, int, str]] = set()
        while candidate_queue:
            candidate = candidate_queue.pop(0)
            attempted_candidate_keys.add(
                _endpoint_failure_key(provider.provider_id, candidate)
            )
            try:
                attempt_running()
                dynamic_adaptive_range = (
                    token_resolver is not None
                    and chunk.length > MIN_ADAPTIVE_RANGE_BYTES
                )
                token = (
                    None
                    if token_resolver is not None
                    else token_for_provider(plan, provider.provider_id)
                )
                candidate_provider = Provider(
                    provider_id=provider.provider_id,
                    endpoint_candidates=(candidate,),
                    parallelism_cap=provider.parallelism_cap,
                )
            except BaseException:
                _release_endpoint_half_open(provider.provider_id, candidate)
                raise
            try:
                if (
                    direct_whole_file
                    and not dynamic_adaptive_range
                ):
                    _, request_evidence = _download_direct_chunk(
                        candidate_provider,
                        chunk,
                        fd=checkpoint.fd,
                        token=token,
                        plan_id=str(plan.get("plan_id") or ""),
                        consumer_id=str(plan.get("consumer_id") or ""),
                        timeout=timeout,
                        continue_callback=attempt_running,
                        token_resolver=token_resolver,
                        provider_limiter=provider_request_limiters[
                            provider.provider_id
                        ],
                        provider_limit=provider.parallelism_cap,
                        ca_file=ca_file,
                    )
                else:
                    request_limiter = (
                        localapi_request_limiters[provider.provider_id]
                        if candidate.transport_mode == "tailscale_localapi"
                        else None
                    )
                    range_chunk = chunk
                    if piece is not None:
                        range_chunk = dataclass_replace(
                            chunk,
                            offset=chunk.offset + piece.start,
                            length=piece.end - piece.start,
                            sha256=None,
                        )
                        range_target: dict[str, Any] = {
                            "destination_offset": chunk.offset - requested_offset + piece.start,
                            "fd": checkpoint.fd,
                            "resume_bytes": 0,
                            "range_progress_callback": None,
                            "writer": guarded_write,
                            "range_end": range_end_callback(slot, piece),
                        }
                    elif hedge:
                        range_target = {
                            "destination_offset": 0,
                            "fd": scratch_fd,
                            "resume_bytes": 0,
                            "range_progress_callback": None,
                            "writer": None,
                        }
                    else:
                        range_target = {
                            "destination_offset": chunk.offset - requested_offset,
                            "fd": checkpoint.fd,
                            "resume_bytes": checkpoint.partial_bytes(chunk),
                            "range_progress_callback": (
                                guarded_partial
                                if dynamic
                                else lambda bytes_completed, digest: checkpoint.mark_partial(
                                    chunk,
                                    bytes_completed,
                                    digest,
                                )
                            ),
                            "writer": guarded_write if dynamic else None,
                            "range_end": (
                                range_end_callback(slot, slot.primary)
                                if slot.primary is not None
                                else None
                            ),
                        }
                    _, request_evidence = _download_range(
                        candidate_provider,
                        range_chunk,
                        token=token,
                        plan_id=str(plan.get("plan_id") or ""),
                        consumer_id=str(plan.get("consumer_id") or ""),
                        total_bytes=total_bytes,
                        timeout=timeout,
                        continue_callback=attempt_running,
                        token_resolver=token_resolver,
                        provider_limiter=provider_request_limiters[
                            provider.provider_id
                        ],
                        provider_limit=provider.parallelism_cap,
                        request_limiter=request_limiter,
                        request_limit=(
                            localapi_request_limit
                            if request_limiter is not None
                            else None
                        ),
                        ca_file=ca_file,
                        max_retries=(3 if dynamic and len(providers) > 1 else MAX_ADAPTIVE_RANGE_RETRIES),
                        **range_target,
                    )
                _clear_endpoint_failure(provider.provider_id, candidate)
                return candidate, request_evidence, attempt_id
            except (DownloadInterrupted, ProgressCallbackError, _AttemptSuperseded):
                _release_endpoint_half_open(provider.provider_id, candidate)
                raise
            except Exception as exc:
                if slot.completed:
                    # The other attempt won while this one was failing; its
                    # error says nothing about the chunk any more.
                    _release_endpoint_half_open(provider.provider_id, candidate)
                    raise _AttemptSuperseded(
                        f"chunk {chunk.chunk_id} was completed by another attempt"
                    ) from None
                if isinstance(exc, ChunkIntegrityError) and not hedge:
                    # A prefix is locally durable, not independently
                    # authoritative. Once the complete chunk hash rejects
                    # it, no provider failover may reuse that prefix.
                    checkpoint.clear_partial(chunk)
                if _is_endpoint_liveness_failure(exc):
                    _record_endpoint_failure(
                        provider.provider_id,
                        candidate,
                        now=time.monotonic(),
                    )
                else:
                    _release_endpoint_half_open(provider.provider_id, candidate)
                provider_error = exc
                with endpoint_failover_lock:
                    if len(endpoint_failovers) < MAX_ENDPOINT_FAILOVER_EVIDENCE:
                        failover = {
                            "chunk_id": chunk.chunk_id,
                            "provider_id": provider.provider_id,
                            "candidate_index": candidate.candidate_index,
                            "path_type": candidate.path_type,
                            "transport_mode": candidate.transport_mode,
                            "error_code": _exception_code(exc),
                        }
                        if piece is not None:
                            failover["split_range"] = True
                        elif hedge:
                            failover["hedge"] = True
                        endpoint_failovers.append(failover)
                report(
                    _chunk_event(
                        chunk,
                        "failed",
                        0,
                        provider_id=provider.provider_id,
                        error=exc,
                        endpoint=candidate,
                        attempt_scope="endpoint",
                        attempt_id=attempt_id,
                    )
                )
                if not candidate_queue:
                    # A path that was cooling before this chunk may become
                    # the only option after the last fresh candidate fails.
                    # Permit one untried half-open attempt, never a loop.
                    candidate_queue.extend(
                        _runtime_endpoint_candidates(
                            provider,
                            exclude_keys=attempted_candidate_keys,
                        )
                    )
        if provider_error is None:
            provider_error = DownloadError(f"provider {provider.provider_id} has no endpoint")
        report(
            _chunk_event(
                chunk,
                "failed",
                0,
                provider_id=provider.provider_id,
                error=provider_error,
                attempt_scope="provider",
                attempt_id=attempt_id,
            )
        )
        if not hedge:
            with provider_failure_lock:
                providers_failed.add(provider.provider_id)
        raise _ProviderAttemptFailed(provider_error)

    def split_chunk_verified(chunk: Chunk) -> bool:
        digest = hashlib.sha256()
        _update_digest_from_fd(
            digest,
            checkpoint.fd,
            chunk.offset - requested_offset,
            chunk.length,
        )
        return digest.hexdigest() == chunk.sha256

    def run_split_range(
        chunk: Chunk,
        slot: _ChunkSlot,
        work: _RangeWork,
        provider_id: str,
    ) -> _ChunkOutcome:
        """Download one split range; on failure hand it back to its chunk."""
        with slot.lock:
            work.begin(provider_id)
        started = time.monotonic()
        try:
            try_provider(chunk, slot, provider_id, piece=work)
        except _AttemptSuperseded:
            return _ChunkOutcome(chunk, "superseded")
        except (_ProviderAttemptFailed, OSError):
            lanes.record_failure(provider_id)
            with slot.lock:
                slot.split_excluded.add(provider_id)
                work.state = "orphan"
                work.provider_id = None
                slot.changed.notify_all()
            return _ChunkOutcome(chunk, "range_failed")
        finally:
            lanes.release(provider_id)
        with slot.lock:
            landed = work.end - work.start
            work.state = "done"
            work.position = work.end
            work.provider_id = None
            slot.changed.notify_all()
        lanes.record_success(
            provider_id,
            landed,
            time.monotonic() - started,
            whole_chunk=False,
        )
        return _ChunkOutcome(chunk, "range_done", provider_id=provider_id)

    def run_split(chunk: Chunk, work: _RangeWork, provider_id: str) -> _ChunkOutcome:
        try:
            return run_split_range(chunk, slots[chunk.key], work, provider_id)
        finally:
            adjust_busy(-1)

    def run_hedge_counted(chunk: Chunk, provider_id: str) -> _ChunkOutcome:
        try:
            return run_hedge(chunk, provider_id)
        finally:
            adjust_busy(-1)

    def finish_split_ranges(
        chunk: Chunk,
        slot: _ChunkSlot,
        order: list[str],
        wait_running: ContinueCallback,
    ) -> None:
        """Wait until every split range of a chunk has landed.

        A range whose Provider failed is taken over here, on any Provider that
        has not failed this chunk yet.
        """
        while True:
            ensure_running()
            with slot.lock:
                if slot.completed:
                    raise _AttemptSuperseded(f"chunk {chunk.chunk_id} was completed by another attempt")
                orphan = next((work for work in slot.ranges if work.state == "orphan"), None)
                if orphan is None:
                    if all(work.state == "done" for work in slot.ranges):
                        return
                    slot.changed.wait(SCHEDULER_POLL_SECONDS)
                    continue
                orphan.state = "claimed"
                excluded = set(slot.split_excluded)
            provider_id = lanes.acquire(order, exclude=excluded, continue_callback=wait_running)
            if provider_id is None:
                raise DownloadError(
                    f"chunk {chunk.chunk_id} split range failed on every provider"
                )
            adjust_busy(1)
            try:
                run_split_range(chunk, slot, orphan, provider_id)
            finally:
                adjust_busy(-1)

    def run_chunk(chunk: Chunk) -> _ChunkOutcome:
        # The caller counted this primary as busy when it submitted it.  The
        # share is given back once the primary's own range has landed, while it
        # waits for split ranges, and taken again if the chunk must restart.
        holding = True

        def release_share() -> None:
            nonlocal holding
            if holding:
                holding = False
                adjust_busy(-1)

        def retake_share() -> None:
            nonlocal holding
            if not holding:
                holding = True
                adjust_busy(1)

        try:
            return run_primary(chunk, release_share, retake_share)
        finally:
            release_share()

    def run_primary(
        chunk: Chunk,
        release_share: Callable[[], None],
        retake_share: Callable[[], None],
    ) -> _ChunkOutcome:
        ensure_running()
        slot = slots[chunk.key]
        if chunk.key in checkpoint.completed:
            checkpoint_provider = checkpoint.providers[chunk.key]
            event = _chunk_event(
                chunk,
                "completed",
                chunk.length,
                provider_id=checkpoint_provider,
                resumed=True,
                attempt_id=f"resume_{hashlib.sha256(chunk.key.encode('utf-8')).hexdigest()[:32]}",
            )
            with slot.lock:
                slot.completed = True
            slot.changed.notify_all()
            if full_file:
                # Reopening a checkpoint re-hashes every completed chunk, so a
                # restored hashed chunk is already durable and verified.
                report_now = realtime_progress and bool(chunk.sha256)
                with deferred_lock:
                    deferred_events[chunk.chunk_id] = event
                    if report_now:
                        reported_chunk_ids.add(chunk.chunk_id)
                if report_now:
                    _notify(progress_callback, event)
            else:
                _notify(progress_callback, event)
            return _ChunkOutcome(
                chunk,
                "completed",
                provider_id=checkpoint_provider,
                resumed=True,
            )

        def lane_wait_running() -> None:
            ensure_running()
            if slot.completed:
                raise _AttemptSuperseded(f"chunk {chunk.chunk_id} was completed by another attempt")

        static_order = [
            provider.provider_id
            for provider in _provider_order(chunk, planned_providers)
        ]
        dynamic_order = scheduling_order(chunk) if dynamic else []
        tried: set[str] = set()
        last_error: Optional[BaseException] = None
        if splitting:
            with slot.lock:
                if slot.primary is None and not slot.split_disabled:
                    slot.primary = _RangeWork(start=0, end=chunk.length, position=0)
        while True:
            try:
                if dynamic_order:
                    provider_id = lanes.acquire(
                        dynamic_order,
                        exclude=tried,
                        continue_callback=lane_wait_running,
                    )
                else:
                    provider_id = next(
                        (item for item in static_order if item not in tried),
                        None,
                    )
            except _AttemptSuperseded:
                return _ChunkOutcome(chunk, "superseded")
            if provider_id is None:
                break
            tried.add(provider_id)
            with slot.lock:
                superseded = slot.completed
                if not superseded:
                    slot.provider_id = provider_id
                    slot.started = time.monotonic()
                    if slot.primary is not None:
                        slot.primary.begin(provider_id)
            if superseded:
                if dynamic_order:
                    lanes.release(provider_id)
                return _ChunkOutcome(chunk, "superseded")
            attempt_started = time.monotonic()
            try:
                candidate, request_evidence, attempt_id = try_provider(chunk, slot, provider_id)
            except _ProviderAttemptFailed as failure:
                lanes.record_failure(provider_id)
                last_error = failure.error
                continue
            except _AttemptSuperseded:
                return _ChunkOutcome(chunk, "superseded")
            finally:
                if dynamic_order:
                    lanes.release(provider_id)
                with slot.lock:
                    if slot.provider_id == provider_id:
                        slot.provider_id = None
                        slot.started = None
                    if slot.primary is not None:
                        slot.primary.provider_id = None
            own_seconds = time.monotonic() - attempt_started
            own_bytes = chunk.length
            split_ranges = 0
            if slot.primary is not None:
                with slot.lock:
                    slot.primary.state = "done"
                    own_bytes = slot.primary.end
                    split_ranges = len(slot.ranges)
            if split_ranges:
                release_share()
                try:
                    finish_split_ranges(chunk, slot, dynamic_order, lane_wait_running)
                except _AttemptSuperseded:
                    return _ChunkOutcome(chunk, "superseded")
                if chunk.sha256 and not split_chunk_verified(chunk):
                    # One of the ranges delivered bad bytes.  Restart the chunk
                    # whole, so the streaming hash pins down the Provider.
                    with slot.lock:
                        superseded = slot.completed
                        if not superseded:
                            slot.primary = None
                            slot.ranges = []
                            slot.split_disabled = True
                    if superseded:
                        return _ChunkOutcome(chunk, "superseded")
                    checkpoint.clear_partial(chunk)
                    with scheduler_stats_lock:
                        scheduler_stats["split_hash_retries"] += 1
                    last_error = ChunkIntegrityError(
                        f"chunk {chunk.chunk_id} SHA-256 mismatch after a split download"
                    )
                    tried.discard(provider_id)
                    retake_share()
                    continue
            if not commit_chunk(chunk, slot, provider_id, candidate, attempt_id):
                return _ChunkOutcome(chunk, "superseded")
            lanes.record_success(
                provider_id,
                own_bytes,
                own_seconds,
                whole_chunk=not split_ranges,
            )
            if provider_id != chunk.provider_id:
                with scheduler_stats_lock:
                    scheduler_stats["reassigned_chunks"] += 1
            return _ChunkOutcome(
                chunk,
                "completed",
                provider_id=provider_id,
                candidate=candidate,
                request_evidence=request_evidence,
                split_ranges=split_ranges,
            )
        raise DownloadError(
            f"chunk {chunk.chunk_id} failed on every provider: {last_error or 'no provider available'}"
        ) from last_error

    def run_hedge(chunk: Chunk, provider_id: str) -> _ChunkOutcome:
        slot = slots[chunk.key]
        scratch_fd = -1
        scratch_path: Optional[Path] = None
        try:
            try:
                scratch_fd, scratch_path = _open_hedge_file(part_path, chunk.length)
                attempt_started = time.monotonic()
                candidate, request_evidence, attempt_id = try_provider(
                    chunk,
                    slot,
                    provider_id,
                    scratch_fd=scratch_fd,
                )
            except _AttemptSuperseded:
                return _ChunkOutcome(chunk, "superseded", hedged=True)
            except (_ProviderAttemptFailed, OSError):
                lanes.record_failure(provider_id)
                with slot.lock:
                    slot.hedge_excluded.add(provider_id)
                return _ChunkOutcome(chunk, "hedge_failed", hedged=True)
            finally:
                lanes.release(provider_id)
                with slot.lock:
                    slot.hedge_provider_id = None
            if not commit_chunk(
                chunk,
                slot,
                provider_id,
                candidate,
                attempt_id,
                scratch_fd=scratch_fd,
            ):
                return _ChunkOutcome(chunk, "superseded", hedged=True)
            lanes.record_success(
                provider_id,
                chunk.length,
                time.monotonic() - attempt_started,
            )
            with scheduler_stats_lock:
                scheduler_stats["hedges_won"] += 1
                if provider_id != chunk.provider_id:
                    scheduler_stats["reassigned_chunks"] += 1
            return _ChunkOutcome(
                chunk,
                "completed",
                provider_id=provider_id,
                candidate=candidate,
                request_evidence=request_evidence,
                hedged=True,
            )
        finally:
            if scratch_fd >= 0:
                os.close(scratch_fd)
            if scratch_path is not None:
                scratch_path.unlink(missing_ok=True)

    try:
        parallelism = min(max(int(plan.get("parallelism") or 1), 1), MAX_PARALLELISM, len(chunks))
        executor = concurrent.futures.ThreadPoolExecutor(
            # A primary waiting for its split ranges keeps its thread but not
            # its share of the parallelism, so helpers need threads of their own.
            max_workers=parallelism * 2 if dynamic else parallelism,
            thread_name_prefix="vpsagg-range",
        )
        abandon_losers = False
        try:
            queue = collections.deque(chunks)
            completed_chunks = 0
            futures: dict[concurrent.futures.Future[_ChunkOutcome], tuple[str, Chunk]] = {}

            def submit_next() -> bool:
                ensure_running()
                if not queue:
                    return False
                chunk = queue.popleft()
                adjust_busy(1)
                futures[executor.submit(run_chunk, chunk)] = ("primary", chunk)
                return True

            def split_once() -> bool:
                """Cut the in-flight range expected to finish last."""
                now = time.monotonic()
                candidates: list[tuple[float, int, Chunk, _ChunkSlot, _RangeWork, Optional[float]]] = []
                seen: set[str] = set()
                for _, chunk in futures.values():
                    if chunk.key in seen:
                        continue
                    seen.add(chunk.key)
                    slot = slots[chunk.key]
                    with slot.lock:
                        if slot.completed or slot.split_disabled or slot.primary is None:
                            continue
                        for work in (slot.primary, *slot.ranges):
                            if (
                                work.state != "active"
                                or not work.adaptive
                                or work.provider_id is None
                            ):
                                continue
                            remaining = work.end - work.position
                            if remaining < 2 * MIN_SPLIT_BYTES + SPLIT_ALIGN_BYTES:
                                continue
                            rate = work.observed_rate(now) or lanes.rate(work.provider_id)
                            seconds_left = remaining / rate if rate else math.inf
                            candidates.append((seconds_left, remaining, chunk, slot, work, rate))
                candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
                for _, _, chunk, slot, work, rate in candidates:
                    with slot.lock:
                        excluded = set(slot.split_excluded)
                    helper_id = lanes.try_acquire_hedge(scheduling_order(chunk), exclude=excluded)
                    if helper_id is None:
                        continue
                    helper_rate = lanes.rate(helper_id)
                    with slot.lock:
                        point = (
                            None
                            if slot.completed or work.state != "active" or work.provider_id is None
                            else _split_point(work, rate, helper_rate)
                        )
                        if point is not None:
                            piece = _RangeWork(
                                start=point,
                                end=work.end,
                                position=point,
                                provider_id=helper_id,
                                state="claimed",
                            )
                            work.end = point
                            slot.ranges.append(piece)
                    if point is None:
                        lanes.release(helper_id)
                        continue
                    adjust_busy(1)
                    futures[executor.submit(run_split, chunk, piece, helper_id)] = ("split", chunk)
                    with scheduler_stats_lock:
                        scheduler_stats["splits"] += 1
                        scheduler_stats["split_bytes"] += piece.end - piece.start
                    return True
                return False

            def submit_splits() -> None:
                # Like IDM: with no unstarted chunk left, every idle lane cuts
                # the in-flight range that would otherwise finish last.
                if not splitting or queue:
                    return
                while idle_workers() > 0 and split_once():
                    pass

            def submit_hedges() -> None:
                # Hedging spends otherwise idle lanes on the tail only.
                if not dynamic or queue:
                    return
                idle = idle_workers()
                if idle <= 0:
                    return
                hedge_after = lanes.hedge_after_seconds()
                if hedge_after is None:
                    return
                now = time.monotonic()
                stragglers: list[tuple[float, Chunk, _ChunkSlot, str]] = []
                for kind, chunk in futures.values():
                    if kind != "primary":
                        continue
                    slot = slots[chunk.key]
                    with slot.lock:
                        if (
                            slot.completed
                            or slot.provider_id is None
                            or slot.started is None
                            or slot.hedge_provider_id is not None
                            or now - slot.started < hedge_after
                        ):
                            # Split chunks remain eligible for tail hedging if a
                            # slow/stalled primary or split piece keeps dragging.
                            continue
                        stragglers.append((slot.started, chunk, slot, slot.provider_id))
                for _, chunk, slot, incumbent in sorted(stragglers, key=lambda item: item[0]):
                    if idle <= 0:
                        return
                    with slot.lock:
                        exclude = {incumbent, *slot.hedge_excluded}
                    provider_id = lanes.try_acquire_hedge(
                        scheduling_order(chunk),
                        exclude=exclude,
                    )
                    if provider_id is None:
                        continue
                    with slot.lock:
                        if slot.completed or slot.provider_id is None:
                            lanes.release(provider_id)
                            continue
                        slot.hedge_provider_id = provider_id
                    adjust_busy(1)
                    futures[executor.submit(run_hedge_counted, chunk, provider_id)] = ("hedge", chunk)
                    idle -= 1
                    with scheduler_stats_lock:
                        scheduler_stats["hedges_started"] += 1

            try:
                for _ in range(parallelism):
                    if not submit_next():
                        break
                while futures:
                    if completed_chunks == len(chunks):
                        # Only attempts that lost a race remain.  Their writes
                        # and reports are refused, so do not wait for a stalled
                        # socket to reach its timeout.
                        abandon_losers = True
                        break
                    done, _ = concurrent.futures.wait(
                        futures,
                        timeout=SCHEDULER_POLL_SECONDS,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    for future in done:
                        futures.pop(future)
                        outcome = future.result()
                        if outcome.status == "completed":
                            completed_chunks += 1
                            chunk_id = outcome.chunk.chunk_id
                            provider_used[chunk_id] = str(outcome.provider_id)
                            if outcome.resumed:
                                resumed_count += 1
                            elif outcome.candidate is not None:
                                endpoint_used[chunk_id] = {
                                    "provider_id": outcome.provider_id,
                                    "candidate_index": outcome.candidate.candidate_index,
                                    "path_type": outcome.candidate.path_type,
                                    **(
                                        outcome.request_evidence
                                        or _candidate_transport_evidence(outcome.candidate)
                                    ),
                                }
                                if outcome.hedged:
                                    endpoint_used[chunk_id]["hedged"] = True
                                if outcome.split_ranges:
                                    endpoint_used[chunk_id]["split_ranges"] = outcome.split_ranges
                        submit_next()
                    if realtime_progress:
                        checkpoint.flush_if_due()
                        report_durable_completions()
                    submit_splits()
                    submit_hedges()
            except Exception:
                abort_event.set()
                for future in futures:
                    future.cancel()
                raise
        finally:
            # Any other exit must wait: an attempt that has not lost a race
            # may still write to the part file.
            executor.shutdown(wait=not abandon_losers)
        checkpoint.close()
        ensure_running()
        actual_hash = hash_file(part_path)
        ensure_running()
        full_hash_verified = False
        if full_file and content_hash.startswith("sha256:"):
            full_hash_verified = True
            if actual_hash != content_hash:
                checkpoint.discard()
                raise ChunkIntegrityError("assembled file SHA-256 does not match content_hash")
        if full_file:
            with deferred_lock:
                final_events = [
                    deferred_events[chunk.chunk_id]
                    for chunk in sorted(chunks, key=lambda item: item.ordinal)
                    if chunk.chunk_id not in reported_chunk_ids
                ]
                reported_chunk_ids.update(event["chunk_id"] for event in final_events)
            if final_events and batch_progress_callback is not None:
                try:
                    batch_progress_callback(final_events)
                except Exception as exc:
                    raise ProgressCallbackError("progress callback failed") from exc
            else:
                for event in final_events:
                    _notify(progress_callback, event)
        checkpoint.finish(output_path)
    except Exception:
        checkpoint.close()
        raise
    finally:
        close_idle_provider_connections()

    duration_ms = max(1, int((time.monotonic() - start) * 1000))
    verified_chunks = sum(1 for chunk in chunks if chunk.sha256)
    verification = "full_hash" if full_hash_verified else "chunk_hashes" if verified_chunks == len(chunks) else "length_only"
    resumed_range_bytes = sum(
        int(evidence.get("range_resume_bytes") or 0)
        for evidence in endpoint_used.values()
    )
    return {
        "plan_id": plan.get("plan_id"),
        "participant_id": plan.get("consumer_id"),
        "bytes_transferred": requested_length,
        "duration_ms": duration_ms,
        "avg_mbps": round((requested_length * 8 / 1_000_000) / (duration_ms / 1000), 4),
        "success": True,
        "error_code": None,
        "output_path": str(output_path),
        "content_hash": content_hash,
        "actual_hash": actual_hash,
        "full_hash_verified": full_hash_verified,
        "partial_range": not full_file,
        "verification": verification,
        "verified_chunk_count": verified_chunks,
        "chunk_count": len(chunks),
        "resumed_chunk_count": resumed_count,
        "resumed_range_bytes": resumed_range_bytes,
        "resumed_range_chunk_count": sum(
            1
            for evidence in endpoint_used.values()
            if int(evidence.get("range_resume_bytes") or 0) > 0
        ),
        "requested_offset": requested_offset,
        "requested_length": requested_length,
        "total_bytes": total_bytes,
        "providers_used": provider_used,
        "endpoints_used": endpoint_used,
        "endpoint_evidence": endpoint_evidence,
        "endpoint_failovers": endpoint_failovers,
        "providers_failed": sorted(providers_failed),
        "scheduler": {
            "mode": "dynamic" if dynamic else "static",
            "realtime_progress": realtime_progress,
            "provider_rates_mbps": lanes.rates_mbps(),
            **scheduler_stats,
        },
    }


def _download_legacy_plan(
    plan: dict,
    output_dir: Path,
    *,
    token_resolver: Optional[TokenResolver],
    continue_callback: Optional[ContinueCallback],
    timeout: int,
    ca_file: Optional[str] = None,
) -> dict[str, Any]:
    providers = _providers(plan)
    content_hash = _plan_content_hash(plan)
    output_path = _output_path(plan, output_dir, content_hash, full_file=True)
    part_path = _part_path(output_path, plan, resumable=False)
    start = time.monotonic()
    last_error: Optional[BaseException] = None
    bytes_written = 0
    actual_hash: Optional[str] = None
    selected_provider: Optional[str] = None
    selected_endpoint: Optional[EndpointCandidate] = None
    selected_transport_evidence: dict[str, Any] = {}
    endpoint_failovers: list[dict[str, Any]] = []
    expected_value = plan.get("total_bytes")
    if expected_value is None:
        expected_value = plan.get("requested_length")
    expected_length = int(expected_value) if expected_value is not None else None
    providers, endpoint_evidence = _validated_endpoint_candidates(
        plan,
        providers,
        probe_chunk=None,
        total_bytes=expected_length,
        expected_length=expected_length,
        range_required=False,
        token_resolver=token_resolver,
        continue_callback=continue_callback,
        timeout=timeout,
        ca_file=ca_file,
    )
    for provider in providers.values():
        for candidate in provider.endpoint_candidates:
            try:
                if continue_callback:
                    continue_callback()
                request_evidence: dict[str, Any] = {}
                bytes_written, _ = download(
                    candidate.url,
                    part_path,
                    token=(token_resolver(provider.provider_id) if token_resolver else token_for_provider(plan, provider.provider_id)),
                    headers=_request_headers(
                        token=None,
                        plan_id=str(plan.get("plan_id") or ""),
                        consumer_id=str(plan.get("consumer_id") or ""),
                    ),
                    timeout=timeout,
                    continue_callback=continue_callback,
                    candidate=candidate,
                    transport_evidence=request_evidence,
                    ca_file=ca_file,
                )
                actual_hash = hash_file(part_path)
                if content_hash.startswith("sha256:") and actual_hash != content_hash:
                    raise ChunkIntegrityError(
                        f"whole file SHA-256 mismatch from provider {provider.provider_id}",
                        bytes_completed=bytes_written,
                    )
                selected_provider = provider.provider_id
                selected_endpoint = candidate
                selected_transport_evidence = request_evidence
                break
            except DownloadInterrupted:
                raise
            except Exception as exc:
                last_error = exc
                if len(endpoint_failovers) < MAX_ENDPOINT_FAILOVER_EVIDENCE:
                    endpoint_failovers.append(
                        {
                            "provider_id": provider.provider_id,
                            "candidate_index": candidate.candidate_index,
                            "path_type": candidate.path_type,
                            "transport_mode": candidate.transport_mode,
                            "error_code": _exception_code(exc),
                        }
                    )
        if selected_provider is not None:
            break
    if selected_provider is None or actual_hash is None:
        raise DownloadError(f"whole-file plan failed on every provider: {last_error}") from last_error
    os.replace(part_path, output_path)
    duration_ms = max(1, int((time.monotonic() - start) * 1000))
    return {
        "plan_id": plan.get("plan_id"),
        "participant_id": plan.get("consumer_id"),
        "bytes_transferred": bytes_written,
        "duration_ms": duration_ms,
        "avg_mbps": round((bytes_written * 8 / 1_000_000) / (duration_ms / 1000), 4),
        "success": True,
        "error_code": None,
        "output_path": str(output_path),
        "content_hash": content_hash,
        "actual_hash": actual_hash,
        "full_hash_verified": content_hash.startswith("sha256:"),
        "partial_range": False,
        "verification": "full_hash",
        "verified_chunk_count": 0,
        "chunk_count": 1,
        "resumed_chunk_count": 0,
        "requested_offset": 0,
        "requested_length": bytes_written,
        "total_bytes": bytes_written,
        "providers_used": {"whole-file": selected_provider},
        "endpoints_used": {
            "whole-file": {
                "provider_id": selected_provider,
                "candidate_index": selected_endpoint.candidate_index if selected_endpoint else None,
                "path_type": selected_endpoint.path_type if selected_endpoint else None,
                **selected_transport_evidence,
            }
        },
        "endpoint_evidence": endpoint_evidence,
        "endpoint_failovers": endpoint_failovers,
    }


def report_payload(report: dict) -> dict:
    metadata = {
        "output_path": report.get("output_path"),
        "library_path": report.get("library_path"),
        "content_hash": report.get("content_hash"),
        "actual_hash": report.get("actual_hash"),
        "full_hash_verified": report.get("full_hash_verified", False),
        "partial_range": report.get("partial_range", False),
        "verification": report.get("verification"),
        "verified_chunk_count": report.get("verified_chunk_count", 0),
        "chunk_count": report.get("chunk_count"),
        "resumed_chunk_count": report.get("resumed_chunk_count", 0),
        "resumed_range_bytes": report.get("resumed_range_bytes", 0),
        "resumed_range_chunk_count": report.get("resumed_range_chunk_count", 0),
        "range": {
            "offset": report.get("requested_offset", 0),
            "length": report.get("requested_length"),
            "total_bytes": report.get("total_bytes"),
        },
        "providers_used": report.get("providers_used"),
        "endpoints_used": report.get("endpoints_used"),
        "endpoint_evidence": report.get("endpoint_evidence", []),
        "endpoint_failovers": report.get("endpoint_failovers", []),
        "providers_failed": report.get("providers_failed", []),
    }
    if report.get("scheduler"):
        metadata["scheduler"] = report["scheduler"]
    if report.get("error"):
        metadata["error"] = report["error"]
    return {
        "plan_id": report.get("plan_id"),
        "participant_id": report.get("participant_id"),
        "bytes_transferred": report.get("bytes_transferred", 0),
        "duration_ms": report.get("duration_ms"),
        "avg_mbps": report.get("avg_mbps"),
        "success": report.get("success", False),
        "error_code": report.get("error_code"),
        "metadata_json": json.dumps(metadata, ensure_ascii=False),
    }


def post_report(
    report_url: str,
    report: dict,
    api_key: Optional[str] = None,
    timeout: int = 20,
    *,
    node_token: Optional[str] = None,
    ca_file: Optional[str] = None,
) -> dict:
    if not is_safe_control_endpoint(report_url):
        raise ValueError("control-plane report URL requires HTTPS outside loopback")
    payload = report_payload(report)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "VPSAggregation-DataPlane/0.2.0",
    }
    if node_token:
        headers["X-Node-Token"] = node_token
    elif api_key:
        headers["X-API-Key"] = api_key
    request = urllib.request.Request(report_url, data=body, headers=headers, method="POST")
    effective_ca = (
        (ca_file or "").strip()
        or os.environ.get("VPSAGG_CONTROL_CA_FILE", "").strip()
        or None
    )
    opener_kwargs: dict[str, Any] = (
        {"ca_file": effective_ca} if effective_ca is not None else {}
    )
    with _open_provider_request(request, timeout=timeout, **opener_kwargs) as response:
        response_body = response.read(MAX_REPORT_RESPONSE_BYTES + 1)
        if len(response_body) > MAX_REPORT_RESPONSE_BYTES:
            raise DownloadError("control plane returned an oversized report response")
        if not response_body:
            return {}
        try:
            return json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DownloadError("control plane returned an invalid report response") from exc


def report_url_for_plan(control_url: str, plan_id: str) -> str:
    base = control_url.rstrip("/")
    api_base = base if urllib.parse.urlparse(base).path.rstrip("/").endswith("/api") else f"{base}/api"
    return f"{api_base}/transfers/plans/{urllib.parse.quote(plan_id, safe='')}/reports"


def _resolve_volume_placement(plan: dict) -> Optional[VolumePlacementTarget]:
    """Resolve same-volume staging + account library destination when ``VPSAGG_VOLUME_ROOTS`` is set."""
    volume_roots = parse_volume_roots(os.environ.get("VPSAGG_VOLUME_ROOTS"))
    if not volume_roots:
        return None
    default_volume = os.environ.get("VPSAGG_DEFAULT_VOLUME", "").strip() or None
    default_account = os.environ.get("VPSAGG_DEFAULT_ACCOUNT", "FogMaly").strip() or "FogMaly"
    raw_reserve = os.environ.get("VPSAGG_VOLUME_RESERVE_BYTES", "").strip()
    try:
        reserve_bytes = int(raw_reserve) if raw_reserve else DEFAULT_VOLUME_RESERVE_BYTES
    except ValueError:
        reserve_bytes = DEFAULT_VOLUME_RESERVE_BYTES
    try:
        preferred_volume, account, inner_folder = resolve_volume_folder_routing(
            plan.get("target_folder"),
            explicit_volume=plan.get("target_volume"),
            explicit_account=plan.get("target_account"),
            volume_names=set(volume_roots),
            default_account=default_account,
        )
    except TargetFolderError:
        preferred_volume, account, inner_folder = None, default_account, None
    required_bytes = int(plan.get("requested_length") or plan.get("total_bytes") or 0)
    selected = select_volume_root(
        volume_roots,
        preferred_volume=preferred_volume,
        default_volume=default_volume,
        required_bytes=required_bytes,
        reserve_bytes=reserve_bytes,
    )
    if selected is None or not account:
        return None
    volume_name, volume_root = selected
    staging_dir = volume_root / CAS_DIRNAME
    placement_mode = os.environ.get("VPSAGG_PLACEMENT_MODE", "move").strip().lower() or "move"
    file_mode = parse_octal_mode(os.environ.get("VPSAGG_FILE_MODE"), 0o664)
    dir_mode = parse_octal_mode(os.environ.get("VPSAGG_DIR_MODE"), 0o775)
    owner_ids = resolve_owner_ids(os.environ.get("VPSAGG_STORAGE_OWNER"))
    return VolumePlacementTarget(
        volume_name=volume_name,
        volume_root=volume_root,
        staging_dir=staging_dir,
        account=account,
        target_folder=inner_folder,
        placement_mode=placement_mode,
        file_mode=file_mode,
        dir_mode=dir_mode,
        owner_ids=owner_ids,
    )


def download_from_plan(
    plan: dict,
    output_dir: Path,
    *,
    progress_callback: Optional[ProgressCallback] = None,
    batch_progress_callback: Optional[Callable[[list[dict[str, Any]]], None]] = None,
    token_resolver: Optional[TokenResolver] = None,
    continue_callback: Optional[ContinueCallback] = None,
    timeout: int = DEFAULT_TIMEOUT,
    ca_file: Optional[str] = None,
) -> dict:
    """Execute either a current chunks_json plan or a legacy whole-file plan."""
    if not isinstance(plan, dict):
        raise ValueError("download plan must be an object")
    if not plan.get("content_hash"):
        raise ValueError("download plan is missing content_hash")
    plan_id = str(plan.get("plan_id") or "").strip()
    if plan_id and len(plan_id) > MAX_RESOURCE_ID_LENGTH:
        raise ValueError("download plan plan_id is too long")
    content_hash = _plan_content_hash(plan)
    volume_target = _resolve_volume_placement(plan)
    effective_output_dir = output_dir
    if volume_target is not None:
        volume_target.staging_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(volume_target.staging_dir, 0o700)
        except OSError:
            pass
        effective_output_dir = volume_target.staging_dir
    raw_chunks = plan.get("chunks") if plan.get("chunks") is not None else plan.get("chunks_json")
    chunks = _json_value(raw_chunks, list, "chunks_json", [])
    if chunks and not _is_legacy_whole_file_marker(chunks, content_hash):
        report = _download_chunked_plan(
            plan,
            effective_output_dir,
            progress_callback=progress_callback,
            batch_progress_callback=batch_progress_callback,
            token_resolver=token_resolver,
            continue_callback=continue_callback,
            timeout=timeout,
            ca_file=ca_file,
        )
    else:
        report = _download_legacy_plan(
            plan,
            effective_output_dir,
            token_resolver=token_resolver,
            continue_callback=continue_callback,
            timeout=timeout,
            ca_file=ca_file,
        )
    return _file_verified_report(plan, effective_output_dir, report, volume_target=volume_target)


def _file_verified_report(
    plan: dict,
    output_dir: Path,
    report: dict,
    *,
    volume_target: Optional[VolumePlacementTarget] = None,
) -> dict:
    """入库: file a fully verified copy under the plan's target folder by its original name."""
    if not report.get("success") or report.get("partial_range"):
        return report
    if report.get("verification") not in {"full_hash", "chunk_hashes"} or not report.get("output_path"):
        return report
    name = sanitize_output_filename(plan.get("file_name")) or str(report["content_hash"]).replace(":", "_")
    if volume_target is None:
        volume_target = _resolve_volume_placement(plan)
    if volume_target is not None:
        source_path = Path(report["output_path"])
        try:
            library_path = file_into_account_volume(source_path, volume_target, name)
        except (OSError, ValueError):
            library_path = None
        if library_path:
            report["library_path"] = library_path
            report["target_volume"] = volume_target.volume_name
            if not source_path.exists():
                report["output_path"] = library_path
        return report
    target_folder = plan.get("target_folder")
    if not target_folder:
        return report
    try:
        library_path = file_into_library(Path(report["output_path"]), output_dir, name, target_folder)
    except (OSError, ValueError):
        library_path = None
    if library_path:
        report["library_path"] = library_path
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Download a file from a VPSAggregation download plan JSON")
    parser.add_argument("plan", type=Path, help="Download plan JSON path")
    parser.add_argument("--output-dir", type=Path, default=Path("./downloads"), help="Output directory")
    parser.add_argument("--control-url", default=os.environ.get("VPSAGG_CONTROL_URL"), help="Control-plane API base URL; used to derive report URL")
    parser.add_argument("--report-url", default=os.environ.get("VPSAGG_REPORT_URL"), help="Explicit report POST URL")
    parser.add_argument("--node-token", default=os.environ.get("VPSAGG_NODE_TOKEN"), help="Per-node token for report POST")
    parser.add_argument("--api-key", dest="legacy_api_key", default=os.environ.get("VPSAGG_NODE_API_KEY"), help=argparse.SUPPRESS)
    parser.add_argument("--no-report", action="store_true", help="Do not POST the transfer report")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="Provider HTTP timeout seconds")
    parser.add_argument("--report-timeout", type=int, default=20, help="Report POST timeout seconds")
    args = parser.parse_args()

    try:
        plan = load_plan(args.plan)
        report = download_from_plan(plan, args.output_dir, timeout=args.timeout)
        report_url = args.report_url
        if not report_url and args.control_url and report.get("plan_id"):
            report_url = report_url_for_plan(args.control_url, report["plan_id"])
        if report_url and not args.no_report:
            report["control_report"] = post_report(
                report_url,
                report,
                node_token=args.node_token,
                api_key=args.legacy_api_key,
                timeout=args.report_timeout,
            )
    except (OSError, ValueError, DownloadError, urllib.error.URLError) as exc:
        print(json.dumps({"success": False, "error_code": type(exc).__name__, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["success"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
