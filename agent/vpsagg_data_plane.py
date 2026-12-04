#!/usr/bin/env python3
"""Run the VPSAggregation provider and consumer data plane on one node.

The default process binds the cleartext Range server only to a literal Overlay
address, so WireGuard protects that hop. The explicit token_tls_gateway mode
instead binds loopback behind an end-to-end TLS reverse tunnel and retains the
managed Headscale self-identity and short-lived capability checks.
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from app.agent.consumer_worker import run_once as run_consumer_once
from app.agent.publication import publish_verified_file
from app.agent.data_endpoint_policy import (
    is_loopback_host,
    is_safe_provider_bind_host,
)
from app.agent.provider_server import (
    TRANSPORT_MODE_OVERLAY,
    TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    TRANSPORT_MODES,
    ThreadingHTTPServer,
    serve,
)
from app.agent.provider_sync import (
    SyncError,
    endpoint_for_content,
    request_json,
    sync_manifests,
)
from app.agent.tailscale_localapi import TailscaleLocalAPI, TailscaleLocalAPIError
from vpsagg_agent import AgentError as NetworkProbeError
from vpsagg_agent import execute_network_probe


VERSION = "0.2.0"
LOG = logging.getLogger("vpsaggregation-data-plane")
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}$")
_HEADSCALE_PEER_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MODES = frozenset({"provider", "consumer"})
_MAX_HEADSCALE_PEER_ID = (1 << 63) - 1
STATUS_INTERVAL_SECONDS = 15


class DataPlaneConfigurationError(ValueError):
    pass


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise DataPlaneConfigurationError(f"{name} must be an integer") from None
    if not minimum <= value <= maximum:
        raise DataPlaneConfigurationError(
            f"{name} must be between {minimum} and {maximum}"
        )
    return value


def _api_base(value: str) -> str:
    parsed = urllib.parse.urlsplit(value.strip().rstrip("/"))
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise DataPlaneConfigurationError("VPSAGG_CONTROL_URL is invalid")
    loopback = host in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not loopback:
        raise DataPlaneConfigurationError(
            "VPSAGG_CONTROL_URL must use HTTPS outside local tests"
        )
    path = parsed.path.rstrip("/")
    if path and not path.endswith("/api"):
        raise DataPlaneConfigurationError("VPSAGG_CONTROL_URL must end in /api")
    if not path:
        path = "/api"
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, "", "")
    )


def _modes(value: str) -> frozenset[str]:
    values = frozenset(item.strip().lower() for item in value.split(",") if item.strip())
    if not values or not values.issubset(_MODES):
        raise DataPlaneConfigurationError(
            "VPSAGG_DATA_PLANE_MODES must contain provider and/or consumer"
        )
    return values


@dataclass(frozen=True)
class DataPlaneConfig:
    control_url: str
    node_id: str
    node_token: str
    modes: frozenset[str]
    overlay_host: str
    provider_port: int
    provider_root: Path
    download_root: Path
    state_root: Path
    inventory_interval: int
    consumer_interval: int
    provider_timeout: int
    release_digest: str
    expected_self_peer_id: Optional[str] = None
    tailscale_socket: Optional[str] = None
    require_localapi_identity: bool = False
    provider_transport_mode: str = TRANSPORT_MODE_OVERLAY
    provider_endpoint_base: Optional[str] = None
    tailscale_command: str = "tailscale"
    network_probe_interval: int = 5
    control_ca_file: Optional[str] = None
    data_ca_file: Optional[str] = None

    @classmethod
    def load(cls) -> "DataPlaneConfig":
        node_id = os.environ.get("VPSAGG_NODE_ID", "").strip()
        node_token = os.environ.get("VPSAGG_NODE_TOKEN", "").strip()
        modes = _modes(os.environ.get("VPSAGG_DATA_PLANE_MODES", "consumer"))
        overlay_host = os.environ.get("VPSAGG_OVERLAY_HOST", "").strip()
        expected_self_peer_id = os.environ.get(
            "VPSAGG_EXPECTED_SELF_PEER_ID", ""
        ).strip()
        tailscale_socket = os.environ.get("VPSAGG_TAILSCALE_SOCKET", "").strip()
        require_localapi_identity_raw = os.environ.get(
            "VPSAGG_REQUIRE_LOCALAPI_IDENTITY", "false"
        ).strip().lower()
        provider_transport_mode = (
            os.environ.get("VPSAGG_PROVIDER_TRANSPORT_MODE", "").strip()
            or os.environ.get("VPSAGG_TRANSPORT_MODE", "").strip()
            or TRANSPORT_MODE_OVERLAY
        )
        provider_endpoint_base = os.environ.get(
            "VPSAGG_PROVIDER_ENDPOINT", ""
        ).strip().rstrip("/")
        tailscale_command = os.environ.get(
            "VPSAGG_TAILSCALE_COMMAND", "tailscale"
        ).strip()
        release_digest = os.environ.get("VPSAGG_RELEASE_SHA256", "").strip()
        control_ca_file = os.environ.get("VPSAGG_CONTROL_CA_FILE", "").strip()
        data_ca_file = os.environ.get("VPSAGG_DATA_CA_FILE", "").strip()
        if not _NODE_ID_RE.fullmatch(node_id):
            raise DataPlaneConfigurationError("VPSAGG_NODE_ID is invalid")
        if not 16 <= len(node_token.encode("utf-8")) <= 256 or any(
            character in node_token for character in ("\r", "\n", "\x00")
        ):
            raise DataPlaneConfigurationError("VPSAGG_NODE_TOKEN is invalid")
        if "provider" in modes and not is_safe_provider_bind_host(overlay_host):
            raise DataPlaneConfigurationError(
                "VPSAGG_OVERLAY_HOST must be a literal loopback or Overlay IP"
            )
        if expected_self_peer_id and (
            not _HEADSCALE_PEER_ID_RE.fullmatch(expected_self_peer_id)
            or int(expected_self_peer_id) > _MAX_HEADSCALE_PEER_ID
        ):
            raise DataPlaneConfigurationError(
                "VPSAGG_EXPECTED_SELF_PEER_ID must be a canonical Headscale peer ID"
            )
        if require_localapi_identity_raw not in {"true", "false"}:
            raise DataPlaneConfigurationError(
                "VPSAGG_REQUIRE_LOCALAPI_IDENTITY must be true or false"
            )
        require_localapi_identity = require_localapi_identity_raw == "true"
        if provider_transport_mode not in TRANSPORT_MODES:
            raise DataPlaneConfigurationError(
                "VPSAGG_PROVIDER_TRANSPORT_MODE must be overlay or token_tls_gateway"
            )
        if (
            "provider" in modes
            and provider_transport_mode == TRANSPORT_MODE_OVERLAY
            and not expected_self_peer_id
        ):
            raise DataPlaneConfigurationError(
                "provider mode requires VPSAGG_EXPECTED_SELF_PEER_ID"
            )
        if require_localapi_identity and not expected_self_peer_id:
            raise DataPlaneConfigurationError(
                "managed LocalAPI identity requires VPSAGG_EXPECTED_SELF_PEER_ID"
            )
        if tailscale_socket and (
            not os.path.isabs(tailscale_socket)
            or os.path.normpath(tailscale_socket) != tailscale_socket
            or len(os.fsencode(tailscale_socket)) > 107
            or any(ord(character) < 0x20 or ord(character) == 0x7F for character in tailscale_socket)
        ):
            raise DataPlaneConfigurationError(
                "VPSAGG_TAILSCALE_SOCKET must be a canonical absolute Unix socket path"
            )
        for env_name, ca_value in (
            ("VPSAGG_CONTROL_CA_FILE", control_ca_file),
            ("VPSAGG_DATA_CA_FILE", data_ca_file),
        ):
            if ca_value and any(
                ord(character) < 0x20 or ord(character) == 0x7F
                for character in ca_value
            ):
                raise DataPlaneConfigurationError(f"{env_name} is invalid")
        if (
            not tailscale_command
            or any(
                ord(character) < 0x20 or ord(character) == 0x7F
                for character in tailscale_command
            )
            or (
                "/" in tailscale_command
                and (
                    not os.path.isabs(tailscale_command)
                    or os.path.normpath(tailscale_command) != tailscale_command
                )
            )
        ):
            raise DataPlaneConfigurationError(
                "VPSAGG_TAILSCALE_COMMAND must be a command name or canonical absolute path"
            )
        if require_localapi_identity and not tailscale_socket:
            raise DataPlaneConfigurationError(
                "managed LocalAPI identity requires VPSAGG_TAILSCALE_SOCKET"
            )
        if "provider" in modes and provider_transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY:
            if not is_loopback_host(overlay_host):
                raise DataPlaneConfigurationError(
                    "token_tls_gateway requires VPSAGG_OVERLAY_HOST to be loopback"
                )
            if require_localapi_identity:
                if not tailscale_socket or not expected_self_peer_id:
                    raise DataPlaneConfigurationError(
                        "token_tls_gateway requires the explicit managed LocalAPI identity socket"
                    )
            elif expected_self_peer_id or tailscale_socket:
                raise DataPlaneConfigurationError(
                    "direct_https token_tls_gateway must not configure Headscale LocalAPI identity"
                )
            if not provider_endpoint_base:
                raise DataPlaneConfigurationError(
                    "token_tls_gateway requires VPSAGG_PROVIDER_ENDPOINT"
                )
            try:
                advertised = endpoint_for_content(
                    provider_endpoint_base,
                    "sha256:" + "0" * 64,
                )
            except SyncError as exc:
                raise DataPlaneConfigurationError(
                    "VPSAGG_PROVIDER_ENDPOINT is not a safe TLS endpoint"
                ) from exc
            if urllib.parse.urlsplit(advertised).scheme != "https":
                raise DataPlaneConfigurationError(
                    "token_tls_gateway requires an HTTPS VPSAGG_PROVIDER_ENDPOINT"
                )
            if is_loopback_host(urllib.parse.urlsplit(advertised).hostname or ""):
                raise DataPlaneConfigurationError(
                    "token_tls_gateway requires a remote TLS gateway endpoint"
                )
        elif provider_endpoint_base:
            raise DataPlaneConfigurationError(
                "VPSAGG_PROVIDER_ENDPOINT is supported only by token_tls_gateway"
            )
        if not _SHA256_RE.fullmatch(release_digest):
            raise DataPlaneConfigurationError(
                "VPSAGG_RELEASE_SHA256 must be a canonical SHA-256 digest"
            )
        return cls(
            control_url=_api_base(os.environ.get("VPSAGG_CONTROL_URL", "")),
            node_id=node_id,
            node_token=node_token,
            modes=modes,
            overlay_host=overlay_host,
            provider_port=_bounded_int("VPSAGG_PROVIDER_PORT", 18080, 1, 65535),
            provider_root=Path(
                os.environ.get("VPSAGG_PROVIDER_ROOT", "/srv/vpsaggregation/shared")
            ),
            download_root=Path(
                os.environ.get(
                    "VPSAGG_DOWNLOAD_ROOT",
                    "/var/lib/vpsaggregation-agent/downloads",
                )
            ),
            state_root=Path(
                os.environ.get(
                    "VPSAGG_DATA_PLANE_STATE_ROOT",
                    "/var/lib/vpsaggregation-agent/data-plane",
                )
            ),
            inventory_interval=_bounded_int(
                "VPSAGG_INVENTORY_INTERVAL_SECONDS", 60, 15, 3600
            ),
            consumer_interval=_bounded_int(
                "VPSAGG_CONSUMER_INTERVAL_SECONDS", 15, 5, 3600
            ),
            provider_timeout=_bounded_int(
                "VPSAGG_PROVIDER_TIMEOUT_SECONDS", 60, 5, 3600
            ),
            release_digest=release_digest,
            expected_self_peer_id=expected_self_peer_id or None,
            tailscale_socket=tailscale_socket or None,
            require_localapi_identity=require_localapi_identity,
            provider_transport_mode=provider_transport_mode,
            provider_endpoint_base=provider_endpoint_base or None,
            tailscale_command=tailscale_command,
            network_probe_interval=_bounded_int(
                "VPSAGG_NETWORK_PROBE_INTERVAL_SECONDS", 5, 1, 60
            ),
            control_ca_file=control_ca_file or None,
            data_ca_file=data_ca_file or None,
        )


def _atomic_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        descriptor = -1
    finally:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _load_hash_state(path: Path) -> set[str]:
    try:
        metadata = path.stat()
        if metadata.st_mode & 0o077:
            return set()
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
        return set()
    if not isinstance(payload, list):
        return set()
    return {
        value
        for value in payload
        if isinstance(value, str) and value.startswith("sha256:") and len(value) == 71
    }


class DataPlaneRuntime:
    def __init__(self, config: DataPlaneConfig):
        self.config = config
        self.stop_event = threading.Event()
        self.server: ThreadingHTTPServer | None = None
        self.threads: list[threading.Thread] = []
        self.inventory_state = config.state_root / "provider-inventory.json"
        self.inventory_status = config.state_root / "provider-control-status.json"
        self.consumer_status = config.state_root / "consumer-control-status.json"
        self.network_probe_status = config.state_root / "network-probe-status.json"
        self.data_plane_status = config.state_root / "data-plane-control-status.json"
        self.process_id = os.getpid()
        self.process_started_at_unix = int(time.time())
        self.status_lock = threading.Lock()
        self.inventory_lock = threading.Lock()
        self.status_ack_event = threading.Event()
        self.status_sequence = 0
        self.last_acknowledged_sequence = 0
        self.component_status = {
            "provider": "starting" if "provider" in config.modes else "disabled",
            "consumer": "starting" if "consumer" in config.modes else "disabled",
            "promotion": "disabled",
        }

    def _status_identity(self) -> dict[str, int | str]:
        return {
            "release_sha256": self.config.release_digest,
            "process_id": self.process_id,
            "process_started_at_unix": self.process_started_at_unix,
        }

    def start(self) -> None:
        self.config.state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.config.state_root, 0o700)
        provider_localapi = None
        if self.config.require_localapi_identity:
            try:
                provider_localapi = TailscaleLocalAPI(
                    self.config.tailscale_socket,
                    timeout=3,
                )
                status = provider_localapi.status(
                    expected_self_peer_id=self.config.expected_self_peer_id or ""
                )
            except TailscaleLocalAPIError as exc:
                raise DataPlaneConfigurationError(
                    f"managed Tailscale LocalAPI identity is unavailable: {exc.code}"
                ) from exc
            if (
                self.config.provider_transport_mode == TRANSPORT_MODE_OVERLAY
                and self.config.overlay_host
                and self.config.overlay_host not in status.addresses
            ):
                raise DataPlaneConfigurationError(
                    "managed Tailscale LocalAPI identity does not own VPSAGG_OVERLAY_HOST"
                )
        if "provider" in self.config.modes:
            self.config.provider_root.mkdir(parents=True, exist_ok=True, mode=0o750)
            serve_kwargs = {}
            if "consumer" in self.config.modes:
                publication_root = self.config.state_root / "published"
                publication_root.mkdir(mode=0o700, exist_ok=True)
                if publication_root.is_symlink():
                    raise DataPlaneConfigurationError("publication cache must not be a symlink")
                serve_kwargs["publication_root"] = publication_root
            if self.config.provider_transport_mode != TRANSPORT_MODE_OVERLAY:
                serve_kwargs["transport_mode"] = self.config.provider_transport_mode
            if (
                self.config.provider_transport_mode == TRANSPORT_MODE_TOKEN_TLS_GATEWAY
                and not self.config.require_localapi_identity
            ):
                serve_kwargs["require_localapi_identity"] = False
            if provider_localapi is not None:
                serve_kwargs["localapi_client"] = provider_localapi
            self.server = serve(
                self.config.provider_root,
                host=self.config.overlay_host,
                port=self.config.provider_port,
                node_id=self.config.node_id,
                node_token=self.config.node_token,
                expected_self_peer_id=self.config.expected_self_peer_id,
                **serve_kwargs,
            )
            self._thread("provider-http", self.server.serve_forever)
            self._set_component_status("provider", "healthy")
        if "consumer" in self.config.modes:
            self.config.download_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.config.download_root, 0o700)
            # Consumer health describes whether the local worker is ready to
            # poll and execute plans.  It cannot depend on a successful poll:
            # the server intentionally requires a healthy Consumer before it
            # lists or leases a plan, so doing so would create a circular
            # bootstrap (and a permanent failure after one transient error).
            self._set_component_status("consumer", "healthy")
        self._thread("data-plane-status", self._status_loop)
        if self.config.expected_self_peer_id:
            # Managed nodes already have an identity-bound Overlay peer map.
            # Claiming structured tasks here closes the gap between the
            # control-plane probe API and the managed data-plane bundle; the
            # task validator still constrains the target to that exact map.
            self._thread("network-probe", self._network_probe_loop)
        if "provider" in self.config.modes:
            self._thread("provider-inventory", self._inventory_loop)
        if "consumer" in self.config.modes:
            self._thread("consumer-worker", self._consumer_loop)
        if {"provider", "consumer"}.issubset(self.config.modes):
            self._set_component_status("promotion", "healthy")
            self._thread("publication-worker", self._publication_loop)

    def _thread(self, name: str, target) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        self.threads.append(thread)

    def stop(self) -> None:
        self.stop_event.set()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        for thread in self.threads:
            thread.join(timeout=10)

    def wait(self) -> None:
        while not self.stop_event.wait(1):
            if any(not thread.is_alive() for thread in self.threads):
                raise RuntimeError("a data-plane worker stopped unexpectedly")

    def _set_component_status(self, component: str, value: str) -> None:
        with self.status_lock:
            self.component_status[component] = value

    def _wait_for_status_authority(self) -> bool:
        """Wait until the control plane acknowledges this exact process.

        Inventory publication and transfer claims are authority-bearing
        operations. Starting either worker before the first status ACK races
        the server-side generation gate during enrollment and upgrades. A
        short poll also lets shutdown interrupt the wait promptly.
        """
        while not self.stop_event.is_set():
            if self.status_ack_event.wait(0.5):
                return True
        return False

    def _next_status_payload(self) -> dict[str, object]:
        with self.status_lock:
            self.status_sequence += 1
            sequence = self.status_sequence
            component_status = dict(self.component_status)
        return {
            "sequence": sequence,
            "release_sha256": self.config.release_digest,
            "process_id": self.process_id,
            "process_started_at_unix": self.process_started_at_unix,
            "observed_at_unix": int(time.time()),
            "modes": sorted(self.config.modes | ({"promotion"} if component_status["promotion"] != "disabled" else set())),
            "reported_up": True,
            "provider_status": component_status["provider"],
            "consumer_status": component_status["consumer"],
            "promotion_status": component_status["promotion"],
        }

    def _control_ca_kwargs(self) -> dict[str, str]:
        if self.config.control_ca_file:
            return {"ca_file": self.config.control_ca_file}
        return {}

    def _report_status_once(self) -> bool:
        payload = self._next_status_payload()
        checked_at = int(time.time())
        try:
            response = request_json(
                "PUT",
                f"{self.config.control_url}/nodes/self/data-plane-status",
                payload,
                node_token=self.config.node_token,
                timeout=10,
                **self._control_ca_kwargs(),
            )
            if (
                not isinstance(response, dict)
                or response.get("node_id") != self.config.node_id
                or response.get("sequence") != payload["sequence"]
                or response.get("release_sha256") != self.config.release_digest
                or response.get("process_id") != self.process_id
                or response.get("process_started_at_unix")
                != self.process_started_at_unix
            ):
                raise SyncError("control plane returned an invalid data-plane status ACK")
            with self.status_lock:
                self.last_acknowledged_sequence = int(payload["sequence"])
            self.status_ack_event.set()
            _atomic_json(
                self.data_plane_status,
                {
                    "success": True,
                    "checked_at_unix": checked_at,
                    "sequence": int(payload["sequence"]),
                    **self._status_identity(),
                },
            )
            return True
        except Exception as exc:
            error_code = type(exc).__name__
            if isinstance(exc, SyncError) and isinstance(exc.status_code, int):
                error_code = f"SyncErrorHTTP{exc.status_code}"
            _atomic_json(
                self.data_plane_status,
                {
                    "success": False,
                    "checked_at_unix": checked_at,
                    "error_code": error_code,
                    **self._status_identity(),
                },
            )
            LOG.warning("data-plane status report failed: %s", error_code)
            return False

    def _status_loop(self) -> None:
        while not self.stop_event.is_set():
            self._report_status_once()
            if self.stop_event.wait(STATUS_INTERVAL_SECONDS):
                return

    def _inventory_generation(self) -> dict[str, int | str]:
        with self.status_lock:
            sequence = self.last_acknowledged_sequence
        return {
            "data_plane_sequence": sequence,
            "data_plane_release_sha256": self.config.release_digest,
            "data_plane_process_id": self.process_id,
            "data_plane_process_started_at_unix": self.process_started_at_unix,
        }

    def _inventory_loop(self) -> None:
        if not self._wait_for_status_authority():
            return
        while not self.stop_event.is_set():
            try:
                synced = self._sync_inventory()
                _atomic_json(
                    self.inventory_status,
                    {
                        "success": True,
                        "checked_at_unix": int(time.time()),
                        "file_count": synced,
                        **self._status_identity(),
                    },
                )
            except Exception as exc:
                _atomic_json(
                    self.inventory_status,
                    {
                        "success": False,
                        "checked_at_unix": int(time.time()),
                        "error_code": type(exc).__name__,
                        **self._status_identity(),
                    },
                )
                LOG.warning("provider inventory sync failed: %s", type(exc).__name__)
            self.stop_event.wait(self.config.inventory_interval)

    def _sync_inventory(self) -> int:
        with self.inventory_lock:
            return self._sync_inventory_unlocked()

    def _sync_inventory_unlocked(self) -> int:
        if self.server is None:
            return 0
        catalog = getattr(self.server, "vpsagg_catalog", None)
        if catalog is None:
            raise RuntimeError("provider catalog is unavailable")
        catalog.refresh()
        manifests = catalog.manifests(created_by=self.config.node_id)
        endpoint_base = self.config.provider_endpoint_base or (
            f"http://{self.config.overlay_host}:{self.config.provider_port}"
        )
        sync_manifests(
            manifests,
            control_url=self.config.control_url,
            provider_id=self.config.node_id,
            endpoint_base=endpoint_base,
            node_token=self.config.node_token,
            protocols="http_range",
            expires_seconds=self.config.inventory_interval * 3,
            **self._inventory_generation(),
            **self._control_ca_kwargs(),
        )
        current = {
            str(item["content_hash"])
            for item in manifests
            if isinstance(item, dict) and item.get("content_hash")
        }
        previous = _load_hash_state(self.inventory_state)
        for content_hash in sorted(previous - current):
            encoded_provider = urllib.parse.quote(self.config.node_id, safe="")
            encoded_hash = urllib.parse.quote(content_hash, safe=":")
            try:
                request_json(
                    "DELETE",
                    f"{self.config.control_url}/providers/{encoded_provider}/inventory/{encoded_hash}",
                    node_token=self.config.node_token,
                    **self._control_ca_kwargs(),
                )
            except SyncError as exc:
                if "HTTP 404" not in str(exc):
                    raise
        _atomic_json(self.inventory_state, sorted(current))
        LOG.info("provider inventory synchronized files=%d", len(current))
        return len(current)

    def _publication_once(self) -> int:
        tasks = request_json(
            "GET",
            f"{self.config.control_url}/distributions/publications",
            node_token=self.config.node_token,
            **self._control_ca_kwargs(),
        )
        if not isinstance(tasks, list) or len(tasks) > 10:
            raise ValueError("invalid publication assignments")
        completed = 0
        for task in tasks:
            task_id = task.get("task_id", "")
            if not isinstance(task_id, str) or not re.fullmatch(r"dist_[0-9a-f]{32}", task_id):
                raise ValueError("invalid publication task")
            publish_verified_file(self.config.download_root, self.config.state_root, task["content_hash"], task["size_bytes"])
            self._sync_inventory()
            request_json(
                "POST",
                f"{self.config.control_url}/distributions/{task_id}/published",
                node_token=self.config.node_token,
                **self._control_ca_kwargs(),
            )
            completed += 1
        return completed

    def _publication_loop(self) -> None:
        if not self._wait_for_status_authority():
            return
        while not self.stop_event.is_set():
            try:
                self._publication_once()
                self._set_component_status("promotion", "healthy")
            except Exception as exc:
                self._set_component_status("promotion", "degraded")
                LOG.warning("distribution publication failed: %s", type(exc).__name__)
            self.stop_event.wait(self.config.consumer_interval)

    def _consumer_loop(self) -> None:
        if not self._wait_for_status_authority():
            return
        while not self.stop_event.is_set():
            try:
                ca_kwargs: dict[str, str] = {}
                if self.config.data_ca_file:
                    ca_kwargs["data_ca_file"] = self.config.data_ca_file
                if self.config.control_ca_file:
                    ca_kwargs["control_ca_file"] = self.config.control_ca_file
                results = run_consumer_once(
                    self.config.control_url,
                    self.config.node_id,
                    self.config.download_root,
                    node_token=self.config.node_token,
                    worker_id=f"{self.config.node_id}:system",
                    lease_seconds=60,
                    provider_timeout=self.config.provider_timeout,
                    limit=10,
                    timeout=20,
                    **ca_kwargs,
                )
                if results:
                    succeeded = sum(bool(item.get("success")) for item in results)
                    LOG.info(
                        "consumer cycle completed plans=%d succeeded=%d",
                        len(results),
                        succeeded,
                    )
                self._set_component_status("consumer", "healthy")
                _atomic_json(
                    self.consumer_status,
                    {
                        "success": True,
                        "checked_at_unix": int(time.time()),
                        "plan_count": len(results),
                        "succeeded_count": sum(
                            bool(item.get("success")) for item in results
                        ),
                        **self._status_identity(),
                    },
                )
            except Exception as exc:
                _atomic_json(
                    self.consumer_status,
                    {
                        "success": False,
                        "checked_at_unix": int(time.time()),
                        "error_code": type(exc).__name__,
                        **self._status_identity(),
                    },
                )
                LOG.warning("consumer cycle failed: %s", type(exc).__name__)
            self.stop_event.wait(self.config.consumer_interval)

    def _tailscale_probe_command(self) -> list[str]:
        command = [self.config.tailscale_command]
        if self.config.tailscale_socket:
            command.append(f"--socket={self.config.tailscale_socket}")
        return command

    def _network_probe_once(self) -> bool:
        task = request_json(
            "POST",
            f"{self.config.control_url}/network/probes/tasks/claim",
            {},
            node_token=self.config.node_token,
            timeout=10,
            **self._control_ca_kwargs(),
        )
        if task is None:
            return False
        payload = execute_network_probe(
            task,
            self._tailscale_probe_command(),
        )
        task_id = task.get("task_id") if isinstance(task, dict) else None
        if not isinstance(task_id, str):
            raise NetworkProbeError("network probe task identity is missing")
        request_json(
            "POST",
            (
                f"{self.config.control_url}/network/probes/tasks/"
                f"{urllib.parse.quote(task_id, safe='')}/result"
            ),
            payload,
            node_token=self.config.node_token,
            timeout=20,
            **self._control_ca_kwargs(),
        )
        _atomic_json(
            self.network_probe_status,
            {
                "success": True,
                "checked_at_unix": int(time.time()),
                "task_id": task_id,
                "path_type": payload.get("path_type", "unknown"),
                **self._status_identity(),
            },
        )
        return True

    def _network_probe_loop(self) -> None:
        if not self._wait_for_status_authority():
            return
        while not self.stop_event.is_set():
            try:
                completed = self._network_probe_once()
            except Exception as exc:
                error_code = type(exc).__name__
                if isinstance(exc, SyncError) and isinstance(exc.status_code, int):
                    error_code = f"SyncErrorHTTP{exc.status_code}"
                _atomic_json(
                    self.network_probe_status,
                    {
                        "success": False,
                        "checked_at_unix": int(time.time()),
                        "error_code": error_code,
                        **self._status_identity(),
                    },
                )
                LOG.warning("network probe cycle failed: %s", error_code)
                completed = False
            # A completed task may have queued successors; claim again soon.
            # Empty/error cycles use the configured bounded poll interval.
            delay = 1 if completed else self.config.network_probe_interval
            if self.stop_event.wait(delay):
                return


def main() -> int:
    if "--version" in sys.argv[1:]:
        print(VERSION)
        return 0
    logging.basicConfig(
        level=getattr(logging, os.environ.get("VPSAGG_LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = DataPlaneConfig.load()
        runtime = DataPlaneRuntime(config)
        runtime.start()
    except (DataPlaneConfigurationError, OSError, ValueError) as exc:
        LOG.error("data-plane startup rejected: %s", exc)
        return 2

    def stop(_signum: int, _frame) -> None:
        runtime.stop_event.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        runtime.wait()
    except RuntimeError as exc:
        LOG.error("data-plane stopped: %s", exc)
        return 1
    finally:
        runtime.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
