#!/usr/bin/env python3
"""VPSAggregation node agent.

The agent deliberately depends only on the Python standard library so it can
run on small VPS and NAS hosts. It enrolls once, stores the node token with
0600 permissions, reports heartbeats, and publishes normalized capabilities.
"""
from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import logging
import math
import os
import platform
import random
import re
import shutil
import signal
import socket
import ssl
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional


VERSION = "0.4.0"
REMOTE_EXEC_MAX_COMMAND_BYTES = 4_000
REMOTE_EXEC_MAX_OUTPUT_BYTES = 256 * 1024
REMOTE_EXEC_MAX_PENDING_RESULTS = 64
DEFAULT_CONFIG_PATH = "/etc/vpsaggregation-agent/config.json"
LOG = logging.getLogger("vpsaggregation-agent")

_HEADSCALE_NODE_ID_RE = re.compile(r"^[0-9]{1,20}$")
_SAFE_RELAY_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SECRET_MARKERS = (
    "nodekey:",
    "machinekey:",
    "discokey:",
    "privatekey:",
    "preauthkey:",
    "tskey-",
)
_NETWORK_LINK_PAYLOAD_FIELDS = (
    "path_type",
    "relay_region",
    "endpoint",
    "rtt_ms",
    "mtu",
    "successful",
)


class AgentError(RuntimeError):
    """Expected configuration, enrollment, or control-plane failure."""


class ControlPlaneError(AgentError):
    """An HTTP request reached the control plane but did not succeed."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def _csv(value: Any, default: Iterable[str] = ()) -> tuple[str, ...]:
    if value is None:
        values = list(default)
    elif isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        raise AgentError("roles and capabilities must be strings or arrays")
    return tuple(sorted({str(item).strip().lower() for item in values if str(item).strip()}))


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _default_state_path() -> str:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return "/var/lib/vpsaggregation-agent/state.json"
    return str(Path.home() / ".local/state/vpsaggregation-agent/state.json")


def _is_loopback_host(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def normalize_api_endpoint(endpoint: str, *, allow_insecure_transport: bool = False) -> str:
    endpoint = endpoint.strip().rstrip("/")
    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AgentError("endpoint must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise AgentError("endpoint must not contain credentials")
    hostname = parsed.hostname or ""
    if parsed.scheme == "http" and not (
        _is_loopback_host(hostname) or allow_insecure_transport
    ):
        raise AgentError("non-loopback control-plane endpoints must use HTTPS")
    path = parsed.path.rstrip("/")
    if not path.endswith("/api"):
        path = f"{path}/api" if path else "/api"
    return urllib.parse.urlunparse(parsed._replace(path=path, params="", query="", fragment=""))


def _parse_disk_paths(raw: Any) -> tuple[tuple[str, str], ...]:
    """Parse ``volume1=/volume1,volume2=/volume2`` or a dict/list into ``(name, path)`` pairs."""
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    if isinstance(raw, dict):
        items = [(str(k).strip(), str(v).strip()) for k, v in raw.items()]
    elif isinstance(raw, (list, tuple)):
        items = []
        for item in raw:
            if isinstance(item, str) and "=" in item:
                k, v = item.split("=", 1)
                items.append((k.strip(), v.strip()))
            elif isinstance(item, str) and item.strip():
                p = item.strip()
                items.append((Path(p).name or "root", p))
    else:
        items = []
        for token in str(raw or "").split(","):
            token = token.strip()
            if not token:
                continue
            if "=" in token:
                k, v = token.split("=", 1)
                items.append((k.strip(), v.strip()))
            else:
                items.append((Path(token).name or "root", token))
    for name, path in items:
        if not name or not path or name in seen:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            continue
        seen.add(name)
        pairs.append((name, path))
    return tuple(pairs)


@dataclass
class AgentConfig:
    endpoint: str
    node_token: str = field(default="", repr=False)
    enrollment_key: str = field(default="", repr=False)
    node_id: str = ""
    node_name: str = field(default_factory=socket.gethostname)
    region: str = ""
    ip_address: str = ""
    interval_seconds: float = 15.0
    request_timeout_seconds: float = 10.0
    capability_sync_seconds: float = 60.0
    roles: tuple[str, ...] = ("worker",)
    capabilities: tuple[str, ...] = ()
    state_path: str = field(default_factory=_default_state_path)
    disk_path: str = "/"
    disk_paths: tuple[tuple[str, str], ...] = ()
    ca_file: str = ""
    verify_tls: bool = True
    allow_insecure_transport: bool = False
    tailscale_command: str = "tailscale"
    nominal_bandwidth_mbps: float = 0.0

    @classmethod
    def load(cls, path: Optional[str] = None) -> "AgentConfig":
        config_path = Path(path or os.environ.get("VPSAGG_CONFIG", DEFAULT_CONFIG_PATH))
        raw: dict[str, Any] = {}
        if config_path.exists():
            try:
                raw = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise AgentError(f"cannot read config {config_path}: {exc}") from exc
            if not isinstance(raw, dict):
                raise AgentError("agent config must be a JSON object")
            try:
                mode = config_path.stat().st_mode & 0o777
                if mode & 0o077:
                    LOG.warning("config permissions are %03o; use 600 when it contains secrets", mode)
            except OSError:
                pass

        def value(key: str, env_name: str, default: Any = "") -> Any:
            return os.environ.get(env_name, raw.get(key, default))

        endpoint = str(value("endpoint", "VPSAGG_ENDPOINT", "")).strip()
        if not endpoint:
            raise AgentError("endpoint is required in config or VPSAGG_ENDPOINT")

        try:
            interval = float(value("interval_seconds", "VPSAGG_INTERVAL_SECONDS", 15))
            timeout = float(value("request_timeout_seconds", "VPSAGG_REQUEST_TIMEOUT_SECONDS", 10))
            capability_sync = float(value("capability_sync_seconds", "VPSAGG_CAPABILITY_SYNC_SECONDS", 60))
        except (TypeError, ValueError) as exc:
            raise AgentError("interval and timeout settings must be numeric") from exc
        if interval < 5:
            raise AgentError("interval_seconds must be at least 5")
        if timeout <= 0:
            raise AgentError("request_timeout_seconds must be positive")
        if capability_sync < interval:
            capability_sync = interval

        verify_tls = _env_bool("VPSAGG_VERIFY_TLS", bool(raw.get("verify_tls", True)))
        allow_insecure_transport = _env_bool(
            "VPSAGG_ALLOW_INSECURE_TRANSPORT",
            bool(raw.get("allow_insecure_transport", False)),
        )
        normalized = normalize_api_endpoint(
            endpoint,
            allow_insecure_transport=allow_insecure_transport,
        )
        if not verify_tls and not allow_insecure_transport:
            raise AgentError(
                "TLS verification can only be disabled with explicit lab-only insecure transport"
            )

        try:
            nominal_bw = max(0.0, float(value("nominal_bandwidth_mbps", "VPSAGG_NOMINAL_BANDWIDTH_MBPS", 0) or 0))
        except (TypeError, ValueError):
            nominal_bw = 0.0

        return cls(
            endpoint=normalized,
            node_token=str(value("node_token", "VPSAGG_NODE_TOKEN", "")).strip(),
            enrollment_key=str(value("enrollment_key", "VPSAGG_ENROLLMENT_KEY", "")).strip(),
            node_id=str(value("node_id", "VPSAGG_NODE_ID", "")).strip(),
            node_name=str(value("node_name", "VPSAGG_NODE_NAME", socket.gethostname())).strip(),
            region=str(value("region", "VPSAGG_REGION", "")).strip().upper(),
            ip_address=str(value("ip_address", "VPSAGG_IP", "")).strip(),
            interval_seconds=interval,
            request_timeout_seconds=timeout,
            capability_sync_seconds=capability_sync,
            roles=_csv(value("roles", "VPSAGG_ROLES", ["worker"]), ("worker",)),
            capabilities=_csv(value("capabilities", "VPSAGG_CAPABILITIES", [])),
            state_path=str(value("state_path", "VPSAGG_STATE_PATH", _default_state_path())),
            disk_path=str(value("disk_path", "VPSAGG_DISK_PATH", "/")),
            disk_paths=_parse_disk_paths(value("disk_paths", "VPSAGG_DISK_PATHS", "")),
            ca_file=str(value("ca_file", "VPSAGG_CA_FILE", "")).strip(),
            verify_tls=verify_tls,
            allow_insecure_transport=allow_insecure_transport,
            tailscale_command=str(value("tailscale_command", "VPSAGG_TAILSCALE_COMMAND", "tailscale")),
            nominal_bandwidth_mbps=nominal_bw,
        )


class StateStore:
    """Small token/state file with atomic writes and strict permissions."""

    def __init__(self, path: str):
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AgentError(f"cannot read state {self.path}: {exc}") from exc
        if not isinstance(value, dict):
            raise AgentError("agent state must be a JSON object")
        return value

    def save(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix=".state-", dir=str(self.path.parent))
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


class RemoteExecResultSpool:
    """Durable, bounded retry queue for remote-exec results.

    A result is written atomically with mode 0600 before the HTTP submission is
    attempted.  This closes the crash window between executing a command and
    acknowledging it to the control plane.  The queue is deliberately bounded;
    when full the agent stops claiming additional work instead of silently
    discarding evidence.  Files contain only the already bounded result envelope
    and are never followed as symlinks when read.
    """

    PREFIX = "remote-exec-"

    def __init__(self, state_path: str, *, max_items: int = REMOTE_EXEC_MAX_PENDING_RESULTS):
        self.directory = Path(state_path).parent / "remote-exec-results"
        self.max_items = max(1, min(int(max_items), REMOTE_EXEC_MAX_PENDING_RESULTS))

    def _paths(self) -> list[Path]:
        try:
            return sorted(
                (
                    path
                    for path in self.directory.iterdir()
                    if path.is_file() and path.name.startswith(self.PREFIX) and path.suffix == ".json"
                ),
                key=lambda path: (path.stat().st_mtime_ns, path.name),
            )
        except (FileNotFoundError, NotADirectoryError, OSError):
            return []

    def count(self) -> int:
        return len(self._paths())

    def enqueue(self, task_id: str, result: dict[str, Any]) -> bool:
        if not isinstance(task_id, str) or not re.fullmatch(r"rex_[0-9a-f]{16}", task_id):
            raise AgentError("invalid remote execution result task identity")
        result = validate_remote_exec_result(result)
        if self.count() >= self.max_items:
            return False
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        name = f"{self.PREFIX}{task_id}-{os.urandom(8).hex()}.json"
        target = self.directory / name
        fd, temporary = tempfile.mkstemp(prefix=".result-", dir=str(self.directory))
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                json.dump(result, handle, ensure_ascii=False, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            return True
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def items(self) -> list[tuple[Path, str, dict[str, Any]]]:
        result: list[tuple[Path, str, dict[str, Any]]] = []
        for path in self._paths():
            try:
                metadata = path.lstat()
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                    continue
                if metadata.st_size < 2 or metadata.st_size > 1024 * 1024:
                    continue
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(path, flags)
                try:
                    with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                        descriptor = -1
                        payload = validate_remote_exec_result(json.load(handle))
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)
                match = re.match(r"^remote-exec-(rex_[0-9a-f]{16})-[0-9a-f]+\.json$", path.name)
                if not match:
                    continue
                result.append((path, match.group(1), payload))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, AgentError):
                continue
        return result

    @staticmethod
    def remove(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ControlPlaneClient:
    def __init__(self, config: AgentConfig):
        self.config = config
        normalize_api_endpoint(
            config.endpoint,
            allow_insecure_transport=config.allow_insecure_transport,
        )
        if not config.verify_tls and not config.allow_insecure_transport:
            raise AgentError("TLS verification is disabled without the lab-only override")
        self.ssl_context: Optional[ssl.SSLContext] = None
        if config.endpoint.startswith("https://"):
            if config.verify_tls:
                self.ssl_context = ssl.create_default_context(cafile=config.ca_file or None)
            else:
                self.ssl_context = ssl._create_unverified_context()  # noqa: SLF001
        handlers: list[Any] = [urllib.request.ProxyHandler({}), NoRedirectHandler()]
        if self.ssl_context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=self.ssl_context))
        self.opener = urllib.request.build_opener(*handlers)

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
        allow_null: bool = False,
    ) -> dict[str, Any]:
        url = f"{self.config.endpoint}{path}"
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request_headers = {
            "Accept": "application/json",
            "User-Agent": f"VPSAggregation-Agent/{VERSION}",
        }
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with self.opener.open(
                request,
                timeout=self.config.request_timeout_seconds,
            ) as response:
                raw = response.read(1024 * 1024)
        except urllib.error.HTTPError as exc:
            raw_error = exc.read(4096)
            detail = "request rejected"
            try:
                parsed = json.loads(raw_error.decode("utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("detail"), str):
                    detail = parsed["detail"][:300]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            raise ControlPlaneError(f"control plane HTTP {exc.code}: {detail}", exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ControlPlaneError(f"control plane is unreachable: {reason}") from None
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ControlPlaneError("control plane returned invalid JSON") from exc
        if value is None and allow_null:
            return {}
        if not isinstance(value, dict):
            raise ControlPlaneError("control plane returned an unexpected response")
        return value

    def enroll(self, payload: dict[str, Any], enrollment_key: str) -> dict[str, Any]:
        return self._request("POST", "/nodes/", payload, {"X-API-Key": enrollment_key})

    def heartbeat(self, payload: dict[str, Any], node_token: str) -> tuple[dict[str, Any], float]:
        started = time.monotonic()
        response = self._request("POST", "/nodes/heartbeat", payload, {"X-Node-Token": node_token})
        return response, (time.monotonic() - started) * 1000.0

    def report_install_result(
        self,
        status: str,
        scheduler: str,
        message: str,
        node_token: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/nodes/install-result",
            {
                "status": status,
                "scheduler": scheduler or None,
                "message": message or None,
            },
            {"X-Node-Token": node_token},
        )

    def upsert_capability(
        self,
        node_id: str,
        capability_type: str,
        capability_key: str,
        payload: dict[str, Any],
        node_token: str,
    ) -> dict[str, Any]:
        quoted_node = urllib.parse.quote(node_id, safe="")
        quoted_key = urllib.parse.quote(capability_key, safe="")
        path = f"/nodes/{quoted_node}/capabilities/{capability_type}/{quoted_key}"
        return self._request("PUT", path, payload, {"X-Node-Token": node_token})

    def report_provider_network_link(
        self,
        provider_peer_id: str,
        payload: dict[str, Any],
        node_token: str,
    ) -> dict[str, Any]:
        """Report an allowlisted link sample for server-side identity resolution."""
        peer_id = _safe_provider_peer_id(provider_peer_id)
        if peer_id is None:
            raise AgentError("invalid Overlay peer identity")
        safe_payload = _sanitize_network_link_payload(payload)
        path = f"/network/links/by-provider/headscale/{urllib.parse.quote(peer_id, safe='')}"
        return self._request("PUT", path, safe_payload, {"X-Node-Token": node_token})

    def claim_network_probe(self, node_token: str) -> Optional[dict[str, Any]]:
        try:
            return self._request(
                "POST",
                "/network/probes/tasks/claim",
                {},
                {"X-Node-Token": node_token},
            )
        except ControlPlaneError as exc:
            if exc.status_code == 204:
                return None
            raise

    def submit_network_probe(
        self,
        task_id: str,
        payload: dict[str, Any],
        node_token: str,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"probe_[0-9a-f]{32}", task_id):
            raise AgentError("invalid network probe task identity")
        return self._request(
            "POST",
            f"/network/probes/tasks/{task_id}/result",
            payload,
            {"X-Node-Token": node_token},
        )

    def claim_remote_exec(self, node_id: str, node_token: str) -> Optional[dict[str, Any]]:
        if not node_id or len(node_id) > 128:
            raise AgentError("node identity is required for remote execution")
        response = self._request(
            "POST",
            f"/nodes/{urllib.parse.quote(node_id, safe='')}/exec/claim",
            {},
            {"X-Node-Token": node_token},
            allow_null=True,
        )
        return response or None

    def submit_remote_exec(
        self,
        task_id: str,
        result: dict[str, Any],
        node_token: str,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"rex_[0-9a-f]{16}", task_id):
            raise AgentError("invalid remote execution task identity")
        return self._request(
            "POST",
            f"/nodes/exec/{urllib.parse.quote(task_id, safe='')}/result",
            result,
            {"X-Node-Token": node_token},
        )


def _bounded_b64(value: bytes) -> str:
    return base64.b64encode(value[:REMOTE_EXEC_MAX_OUTPUT_BYTES]).decode("ascii")


def validate_remote_exec_result(result: Any) -> dict[str, Any]:
    """Validate a result before it is written to the retry queue or sent."""
    if not isinstance(result, dict) or set(result) - {
        "exit_code", "stdout_b64", "stderr_b64", "error", "claim_token"
    }:
        raise AgentError("remote execution result contains unexpected fields")
    exit_code = result.get("exit_code", 0)
    if isinstance(exit_code, bool) or not isinstance(exit_code, int) or not -255 <= exit_code <= 255:
        raise AgentError("remote execution result exit code is invalid")
    claim_token = result.get("claim_token")
    if not isinstance(claim_token, str) or not re.fullmatch(
        r"vpsrex\.v1\.[A-Za-z0-9_-]{32,96}", claim_token
    ):
        raise AgentError("remote execution result claim is invalid")
    normalized: dict[str, Any] = {
        "exit_code": exit_code,
        "claim_token": claim_token,
    }
    for name in ("stdout_b64", "stderr_b64"):
        value = result.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > 349_528:
            raise AgentError("remote execution result output is too large")
        try:
            decoded = base64.b64decode(value.encode("ascii"), validate=True)
        except (UnicodeEncodeError, ValueError, base64.binascii.Error):
            raise AgentError("remote execution result encoding is invalid") from None
        if len(decoded) > REMOTE_EXEC_MAX_OUTPUT_BYTES:
            raise AgentError("remote execution result output is too large")
        normalized[name] = value
    error = result.get("error")
    if error is not None:
        if not isinstance(error, str) or len(error) > 2048:
            raise AgentError("remote execution result error is invalid")
        normalized["error"] = error
    return normalized


def validate_remote_exec_task(task: Any) -> dict[str, Any]:
    """Validate the narrow task envelope before invoking a shell."""
    if not isinstance(task, dict):
        raise AgentError("remote execution task must be an object")
    allowed = {"task_id", "command_b64", "timeout_seconds", "claim_token", "claim_expires_at"}
    if set(task) != allowed:
        raise AgentError("remote execution task contains unexpected fields")
    task_id = task.get("task_id")
    if not isinstance(task_id, str) or not re.fullmatch(r"rex_[0-9a-f]{16}", task_id):
        raise AgentError("invalid remote execution task identity")
    encoded = task.get("command_b64")
    if not isinstance(encoded, str) or len(encoded) > 8_000:
        raise AgentError("remote execution command is too large")
    timeout_seconds = task.get("timeout_seconds")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 300:
        raise AgentError("remote execution timeout is invalid")
    claim_token = task.get("claim_token")
    if not isinstance(claim_token, str) or not re.fullmatch(
        r"vpsrex\.v1\.[A-Za-z0-9_-]{32,96}", claim_token
    ):
        raise AgentError("remote execution claim is missing")
    claim_expires_at = task.get("claim_expires_at")
    if not isinstance(claim_expires_at, str) or len(claim_expires_at) > 64:
        raise AgentError("remote execution claim expiry is invalid")
    try:
        parsed_expiry = datetime.fromisoformat(claim_expires_at.replace("Z", "+00:00"))
        if parsed_expiry.tzinfo is None:
            parsed_expiry = parsed_expiry.replace(tzinfo=timezone.utc)
        else:
            parsed_expiry = parsed_expiry.astimezone(timezone.utc)
    except ValueError:
        raise AgentError("remote execution claim expiry is invalid") from None
    if parsed_expiry <= datetime.now(timezone.utc):
        raise AgentError("remote execution claim has expired")
    try:
        command = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError, base64.binascii.Error):
        raise AgentError("remote execution command encoding is invalid") from None
    if not 1 <= len(command) <= REMOTE_EXEC_MAX_COMMAND_BYTES:
        raise AgentError("remote execution command is invalid")
    if b"\x00" in command:
        raise AgentError("remote execution command contains a NUL byte")
    try:
        command_text = command.decode("utf-8")
    except UnicodeDecodeError:
        raise AgentError("remote execution command is not UTF-8") from None
    return {
        "task_id": task_id,
        "command": command_text,
        "timeout_seconds": timeout_seconds,
        "claim_token": claim_token,
        "claim_expires_at": parsed_expiry,
    }


def execute_remote_exec_task(task: Any) -> dict[str, Any]:
    validated = validate_remote_exec_task(task)
    temporary = None
    try:
        temporary = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="vpsagg-exec-", suffix=".sh", delete=False
        )
        temporary.write(validated["command"])
        temporary.flush()
        if hasattr(os, "fchmod"):
            os.fchmod(temporary.fileno(), 0o700)
        temporary.close()
        environment = os.environ.copy()
        for name in ("VPSAGG_NODE_TOKEN", "VPSAGG_ENROLLMENT_KEY", "VPSAGG_API_KEY"):
            environment.pop(name, None)
        try:
            completed = subprocess.run(
                ["/bin/bash", temporary.name],
                cwd="/",
                env=environment,
                capture_output=True,
                timeout=validated["timeout_seconds"],
                check=False,
            )
            return {
                "exit_code": int(completed.returncode),
                "stdout_b64": _bounded_b64(completed.stdout or b""),
                "stderr_b64": _bounded_b64(completed.stderr or b""),
                "claim_token": validated["claim_token"],
            }
        except subprocess.TimeoutExpired as exc:
            return {
                "exit_code": 124,
                "stdout_b64": _bounded_b64(exc.stdout or b""),
                "stderr_b64": _bounded_b64(exc.stderr or b""),
                "error": "command timed out",
                "claim_token": validated["claim_token"],
            }
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary.name)
            except OSError:
                pass


def _read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _cpu_times() -> Optional[tuple[int, int]]:
    first = _read_text("/proc/stat").splitlines()
    if not first or not first[0].startswith("cpu "):
        return None
    try:
        values = [int(item) for item in first[0].split()[1:]]
    except ValueError:
        return None
    if len(values) < 4:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def cpu_usage_percent(sample_seconds: float = 0.15) -> Optional[float]:
    before = _cpu_times()
    if before is None:
        return None
    time.sleep(sample_seconds)
    after = _cpu_times()
    if after is None:
        return None
    total_delta = after[0] - before[0]
    idle_delta = after[1] - before[1]
    if total_delta <= 0:
        return None
    return round(max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta)), 2)


def memory_metrics() -> dict[str, float]:
    values: dict[str, int] = {}
    for line in _read_text("/proc/meminfo").splitlines():
        key, separator, rest = line.partition(":")
        if not separator:
            continue
        try:
            values[key] = int(rest.strip().split()[0]) * 1024
        except (ValueError, IndexError):
            continue
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", values.get("MemFree", 0))
    if total <= 0:
        return {}
    total_mb = round(total / 1024 / 1024)
    return {
        "memory_total_mb": total_mb,
        "memory_available_mb": min(float(total_mb), round(available / 1024 / 1024, 2)),
        "memory_usage_pct": round((total - available) * 100.0 / total, 2),
    }


def _connection_count(names: Iterable[str]) -> int:
    total = 0
    for name in names:
        lines = _read_text(name).splitlines()
        total += max(0, len(lines) - 1)
    return total


def _os_name() -> str:
    values: dict[str, str] = {}
    for line in _read_text("/etc/os-release").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value.strip().strip('"')
    return values.get("PRETTY_NAME") or platform.platform()


def _cpu_name() -> str:
    for line in _read_text("/proc/cpuinfo").splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip().lower() in {"model name", "hardware", "processor"}:
            value = value.strip()
            if value and not value.isdigit():
                return value[:128]
    return platform.processor()[:128]


def detect_virtualization() -> str:
    try:
        result = subprocess.run(
            ["systemd-detect-virt"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()[:64]
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        pass
    return ""


def local_route_address(endpoint: str) -> str:
    host = urllib.parse.urlparse(endpoint).hostname
    if not host:
        return ""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect((host, 443))
            return str(sock.getsockname()[0])
    except OSError:
        return ""


def _safe_text(value: Any, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    lowered = text.lower()
    if (
        not text
        or len(text) > maximum
        or any(ord(character) < 32 for character in text)
        or any(marker in lowered for marker in _SECRET_MARKERS)
    ):
        return ""
    return text


def _safe_provider_peer_id(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    peer_id = str(value).strip()
    lowered = peer_id.lower()
    if not _HEADSCALE_NODE_ID_RE.fullmatch(peer_id) or any(marker in lowered for marker in _SECRET_MARKERS):
        return None
    return peer_id


def _safe_ip_addresses(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    addresses: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        try:
            normalized = str(ipaddress.ip_address(item))
        except ValueError:
            continue
        if normalized not in addresses:
            addresses.append(normalized)
    return addresses[:8]


def _finite_metric(value: Any, *, maximum: float) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    metric = float(value)
    if not math.isfinite(metric) or metric < 0 or metric > maximum:
        return None
    return round(metric, 3)


def _peer_rtt_ms(peer: dict[str, Any]) -> Optional[float]:
    for field_name in ("RTTMilliseconds", "RTTMillis", "RTTMs", "LatencyMilliseconds", "LatencyMs"):
        value = _finite_metric(peer.get(field_name), maximum=600_000)
        if value is not None:
            return value
    for field_name in ("RTTSeconds", "LatencySeconds"):
        value = _finite_metric(peer.get(field_name), maximum=600)
        if value is not None:
            return round(value * 1000.0, 3)
    return None


def _peer_mtu(peer: dict[str, Any]) -> Optional[int]:
    for field_name in ("PathMTU", "MTU"):
        value = peer.get(field_name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(float(value)) and float(value).is_integer() and 576 <= int(value) <= 65_535:
            return int(value)
    return None


def tailscale_peer_links(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract only non-secret path samples from the documented peer objects."""
    peers = raw.get("Peer") if isinstance(raw.get("Peer"), dict) else {}
    links: list[dict[str, Any]] = []
    for peer in peers.values():
        if not isinstance(peer, dict):
            continue
        # The Peer map is keyed by node public keys. Only Headscale's numeric ID
        # is safe to send to the control plane for identity resolution.
        provider_peer_id = _safe_provider_peer_id(peer.get("ID"))
        if provider_peer_id is None:
            continue
        online = peer.get("Online") is True
        current_address = _safe_text(peer.get("CurAddr"), 255)
        peer_relay = _safe_text(peer.get("PeerRelay"), 255)
        relay_region = _safe_text(peer.get("Relay"), 32)
        relay_region = relay_region if _SAFE_RELAY_RE.fullmatch(relay_region) else ""

        if not online:
            path_type = "unknown"
            endpoint = ""
            relay_region = ""
        elif current_address:
            path_type = "direct"
            endpoint = current_address
            relay_region = ""
        elif peer_relay:
            path_type = "relay"
            endpoint = peer_relay
            relay_region = ""
        elif relay_region:
            path_type = "relay"
            endpoint = ""
        else:
            path_type = "unknown"
            endpoint = ""

        payload: dict[str, Any] = {
            "path_type": path_type,
            "successful": online,
        }
        if endpoint:
            payload["endpoint"] = endpoint
        if relay_region:
            payload["relay_region"] = relay_region
        if online:
            rtt_ms = _peer_rtt_ms(peer)
            mtu = _peer_mtu(peer)
            if rtt_ms is not None:
                payload["rtt_ms"] = rtt_ms
            if mtu is not None:
                payload["mtu"] = mtu
        links.append({"provider_peer_id": provider_peer_id, "payload": payload})
    return sorted(links, key=lambda item: item["provider_peer_id"])


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_probe_task(task: Any, status_raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(task, dict):
        raise AgentError("network probe task must be an object")
    allowed_fields = {
        "task_id",
        "provider",
        "target_provider_node_id",
        "target_address",
        "kind",
        "packet_count",
        "timeout_seconds",
        "mtu_probe_sizes",
        "expires_at",
        "claim_expires_at",
        "claim_token",
    }
    if set(task) - allowed_fields:
        raise AgentError("network probe task contains unexpected fields")
    task_id = _safe_text(task.get("task_id"), 64)
    provider_peer_id = _safe_provider_peer_id(task.get("target_provider_node_id"))
    provider = task.get("provider")
    kind = task.get("kind")
    if not re.fullmatch(r"probe_[0-9a-f]{32}", task_id):
        raise AgentError("invalid network probe task identity")
    if provider != "headscale" or provider_peer_id is None:
        raise AgentError("unsupported network probe provider identity")
    if kind not in {"ping", "ping_netcheck"}:
        raise AgentError("unsupported network probe kind")
    packet_count = task.get("packet_count")
    timeout_seconds = task.get("timeout_seconds")
    if isinstance(packet_count, bool) or not isinstance(packet_count, int) or not 1 <= packet_count <= 10:
        raise AgentError("network probe packet allowance is invalid")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 5:
        raise AgentError("network probe timeout allowance is invalid")
    sizes = task.get("mtu_probe_sizes")
    if not isinstance(sizes, list) or len(sizes) > 4 or any(
        isinstance(value, bool) or not isinstance(value, int) or not 576 <= value <= 1400
        for value in sizes
    ):
        raise AgentError("network probe MTU allowance is invalid")
    now = datetime.now(timezone.utc)
    expires_at = _parse_timestamp(task.get("expires_at"))
    claim_expires_at = _parse_timestamp(task.get("claim_expires_at"))
    if expires_at is None or claim_expires_at is None or min(expires_at, claim_expires_at) <= now:
        raise AgentError("network probe task has expired")
    claim_token = _safe_text(task.get("claim_token"), 128)
    if len(claim_token) < 32:
        raise AgentError("network probe claim is missing")
    try:
        target_address = str(ipaddress.ip_address(task.get("target_address")))
    except (TypeError, ValueError):
        raise AgentError("network probe target is not an IP address") from None
    peer_values = status_raw.get("Peer") if isinstance(status_raw.get("Peer"), dict) else {}
    matched = []
    for peer in peer_values.values():
        if not isinstance(peer, dict) or _safe_provider_peer_id(peer.get("ID")) != provider_peer_id:
            continue
        if target_address in _safe_ip_addresses(peer.get("TailscaleIPs")):
            matched.append(peer)
    if len(matched) != 1:
        raise AgentError("network probe target did not match the local Overlay peer map")
    expected_seconds = (
        packet_count * (timeout_seconds + 1)
        + 2
        + len(sizes) * (timeout_seconds + 2)
        + (15 if kind == "ping_netcheck" else 0)
    )
    if (min(expires_at, claim_expires_at) - now).total_seconds() < expected_seconds:
        raise AgentError("network probe claim does not cover its approved execution bound")
    return {
        "task_id": task_id,
        "provider": provider,
        "target_provider_node_id": provider_peer_id,
        "target_address": target_address,
        "kind": kind,
        "packet_count": packet_count,
        "timeout_seconds": timeout_seconds,
        "mtu_probe_sizes": sorted(set(sizes)),
        "claim_token": claim_token,
        "peer": matched[0],
    }


_PING_LINE_RE = re.compile(r"\bvia\s+(.+?)\s+in\s+([0-9]+(?:\.[0-9]+)?)(ms|s)\s*$", re.IGNORECASE)


def _parse_ping_output(stdout: str) -> list[dict[str, Any]]:
    replies: list[dict[str, Any]] = []
    for line in stdout.splitlines()[:40]:
        match = _PING_LINE_RE.search(line.strip())
        if match is None:
            continue
        via = match.group(1).strip()
        latency = float(match.group(2)) * (1000.0 if match.group(3).lower() == "s" else 1.0)
        lowered = via.lower()
        if lowered.startswith("derp(") and via.endswith(")"):
            path_type = "relay"
            relay_region = via[5:-1]
            peer_relay = False
            endpoint = ""
        elif lowered.startswith("peer-relay(") and via.endswith(")"):
            path_type = "relay"
            relay_region = ""
            peer_relay = True
            endpoint = via[11:-1]
        else:
            path_type = "direct"
            relay_region = ""
            peer_relay = False
            endpoint = _safe_text(via, 255)
        replies.append(
            {
                "path_type": path_type,
                "relay_region": relay_region if _SAFE_RELAY_RE.fullmatch(relay_region) else "",
                "peer_relay": peer_relay,
                "endpoint": endpoint,
                "latency_ms": round(latency, 3),
            }
        )
    return replies


def _run_probe_command(arguments: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C", "LANG": "C"},
    )


def _optional_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    return None


def _parse_nat_mapping(value: Any, version: int) -> Optional[str]:
    if not isinstance(value, str) or len(value) > 128:
        return None
    text = value.strip()
    try:
        host, port_text = (text[1:].split("]:", 1) if text.startswith("[") else text.rsplit(":", 1))
        address = ipaddress.ip_address(host)
        port = int(port_text)
    except (ValueError, IndexError):
        return None
    if address.version != version or not 1 <= port <= 65535:
        return None
    return f"[{address}]:{port}" if version == 6 else f"{address}:{port}"


def _parse_netcheck(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    protocols = []
    for field_name, name in (("UPnP", "upnp"), ("PMP", "pmp"), ("PCP", "pcp")):
        if raw.get(field_name) is True or str(raw.get(field_name, "")).lower() == "true":
            protocols.append(name)
    preferred = raw.get("PreferredDERP")
    preferred_relay = str(preferred) if isinstance(preferred, int) and preferred > 0 else ""
    return {
        "nat_mapping_v4": _parse_nat_mapping(raw.get("GlobalV4"), 4),
        "nat_mapping_v6": _parse_nat_mapping(raw.get("GlobalV6"), 6),
        "mapping_varies_by_destination": _optional_bool(raw.get("MappingVariesByDestIP")),
        "udp_available": _optional_bool(raw.get("UDP")),
        "ipv4_available": _optional_bool(raw.get("IPv4")),
        "ipv6_available": _optional_bool(raw.get("IPv6")),
        "preferred_relay": preferred_relay,
        "port_mapping_protocols": protocols,
    }


def _probe_command_prefix(command: str | Iterable[str]) -> list[str]:
    values = [command] if isinstance(command, str) else list(command)
    if (
        not values
        or any(
            not isinstance(value, str)
            or not value
            or any(character in value for character in ("\x00", "\r", "\n"))
            for value in values
        )
    ):
        raise AgentError("tailscale probe command is invalid")
    return values


def execute_network_probe(
    task: dict[str, Any],
    command: str | Iterable[str] = "tailscale",
) -> dict[str, Any]:
    command_prefix = _probe_command_prefix(command)
    status_result = _run_probe_command(
        [*command_prefix, "status", "--json"],
        timeout=3,
    )
    try:
        status_raw = json.loads(status_result.stdout) if status_result.returncode == 0 else {}
    except json.JSONDecodeError:
        status_raw = {}
    validated = validate_probe_task(task, status_raw)
    replies: list[dict[str, Any]] = []
    ping = _run_probe_command(
        [
            *command_prefix,
            "ping",
            "--until-direct=false",
            "-c",
            str(validated["packet_count"]),
            "--timeout",
            f"{validated['timeout_seconds']}s",
            validated["target_address"],
        ],
        timeout=validated["packet_count"] * (validated["timeout_seconds"] + 1) + 2,
    )
    replies.extend(_parse_ping_output(ping.stdout))
    replies = replies[: validated["packet_count"]]

    mtu_successes: list[int] = []
    for size in validated["mtu_probe_sizes"]:
        sized = _run_probe_command(
            [
                *command_prefix,
                "ping",
                "--until-direct=false",
                "-c",
                "1",
                "--timeout",
                f"{validated['timeout_seconds']}s",
                "--size",
                str(size),
                validated["target_address"],
            ],
            timeout=validated["timeout_seconds"] + 2,
        )
        if _parse_ping_output(sized.stdout):
            mtu_successes.append(size)

    netcheck: dict[str, Any] = {}
    if validated["kind"] == "ping_netcheck":
        checked = _run_probe_command(
            [*command_prefix, "netcheck", "--format=json"],
            timeout=15,
        )
        if checked.returncode == 0:
            try:
                netcheck = _parse_netcheck(json.loads(checked.stdout))
            except json.JSONDecodeError:
                pass

    latencies = [item["latency_ms"] for item in replies]
    direct = [item for item in replies if item["path_type"] == "direct"]
    relayed = [item for item in replies if item["path_type"] == "relay"]
    final = replies[-1] if replies else {"path_type": "unknown", "relay_region": "", "endpoint": ""}
    attempts = validated["packet_count"]
    payload: dict[str, Any] = {
        "claim_token": validated["claim_token"],
        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "path_type": final["path_type"],
        "rtt_ms": round(statistics.mean(latencies), 3) if latencies else None,
        "jitter_ms": round(statistics.pstdev(latencies), 3) if len(latencies) > 1 else 0.0 if latencies else None,
        "packet_loss_pct": round((attempts - len(replies)) * 100.0 / attempts, 3),
        "mtu": max(mtu_successes) if mtu_successes else None,
        "ping_attempts": attempts,
        "ping_replies": len(replies),
        "direct_replies": len(direct),
        "relay_replies": len(relayed),
        "peer_relay_replies": sum(1 for item in relayed if item["peer_relay"]),
        "mtu_successful_sizes": mtu_successes,
        "path_sequence": [item["path_type"] for item in replies],
        "successful": bool(replies),
        "error_code": None if replies else "no_reply",
        **netcheck,
    }
    if final.get("relay_region"):
        payload["relay_region"] = final["relay_region"]
    if final.get("endpoint"):
        payload["endpoint"] = final["endpoint"]
    return {key: value for key, value in payload.items() if value is not None and value != ""}


def _sanitize_network_link_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AgentError("network link payload must be an object")
    path_type = payload.get("path_type")
    if path_type not in {"direct", "lan", "relay", "subnet", "unknown"}:
        path_type = "unknown"
    safe: dict[str, Any] = {
        "path_type": path_type,
        "successful": payload.get("successful") is True,
    }
    relay_region = _safe_text(payload.get("relay_region"), 32)
    if relay_region and _SAFE_RELAY_RE.fullmatch(relay_region):
        safe["relay_region"] = relay_region
    endpoint = _safe_text(payload.get("endpoint"), 255)
    if endpoint:
        safe["endpoint"] = endpoint
    rtt_ms = _finite_metric(payload.get("rtt_ms"), maximum=600_000)
    if rtt_ms is not None:
        safe["rtt_ms"] = rtt_ms
    mtu = _peer_mtu({"MTU": payload.get("mtu")})
    if mtu is not None:
        safe["mtu"] = mtu
    return {key: safe[key] for key in _NETWORK_LINK_PAYLOAD_FIELDS if key in safe}


def tailscale_status(command: str = "tailscale") -> dict[str, Any]:
    try:
        result = subprocess.run(
            [command, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return {"available": False, "connected": False}
    if result.returncode != 0:
        return {"available": True, "connected": False}
    try:
        raw = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"available": True, "connected": False}
    if not isinstance(raw, dict):
        return {"available": True, "connected": False}
    self_info = raw.get("Self") if isinstance(raw.get("Self"), dict) else {}
    peers = raw.get("Peer") if isinstance(raw.get("Peer"), dict) else {}
    peer_values = [value for value in peers.values() if isinstance(value, dict)]
    addresses = _safe_ip_addresses(self_info.get("TailscaleIPs"))
    backend_state = _safe_text(raw.get("BackendState"), 32)
    connected = backend_state == "Running" and bool(addresses)
    direct_peers = sum(1 for peer in peer_values if peer.get("Online") and peer.get("CurAddr"))
    online_peers = sum(1 for peer in peer_values if peer.get("Online"))
    selected_exit = next((peer for peer in peer_values if peer.get("ExitNode") is True), None)
    exit_status = raw.get("ExitNodeStatus") if isinstance(raw.get("ExitNodeStatus"), dict) else {}
    exit_addresses = _safe_ip_addresses(exit_status.get("TailscaleIPs"))
    exit_node_name = _safe_text((selected_exit or {}).get("DNSName"), 255).rstrip(".")
    return {
        "available": True,
        "connected": connected,
        "backend_state": backend_state,
        "addresses": addresses,
        "dns_name": _safe_text(self_info.get("DNSName"), 255).rstrip("."),
        "relay": _safe_text(self_info.get("Relay"), 32),
        "online": bool(self_info.get("Online", connected)),
        "peer_count": len(peer_values),
        "online_peer_count": online_peers,
        "direct_peer_count": direct_peers,
        "network_mode": "exit_node" if selected_exit or exit_status else "split_tunnel",
        "exit_node": exit_node_name,
        "exit_node_online": bool((selected_exit or {}).get("Online", exit_status.get("Online", False))),
        "exit_node_addresses": exit_addresses,
        "peer_links": tailscale_peer_links(raw),
    }


def collect_inventory(config: AgentConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    memory = memory_metrics()
    disk_volumes: list[dict[str, Any]] = []
    if config.disk_paths:
        for vol_name, vol_path in config.disk_paths:
            try:
                usage = shutil.disk_usage(vol_path)
            except OSError:
                continue
            total_gb = round(usage.total / 1024**3, 3)
            available_gb = round(usage.free / 1024**3, 3)
            if total_gb <= 0:
                continue
            available_gb = min(available_gb, total_gb)
            disk_volumes.append(
                {
                    "name": vol_name,
                    "path": vol_path,
                    "total_bytes": int(usage.total),
                    "available_bytes": int(min(usage.free, usage.total)),
                    "total_gb": total_gb,
                    "available_gb": available_gb,
                }
            )
    try:
        disk = shutil.disk_usage(config.disk_path)
    except OSError:
        disk = None
    try:
        load1, load5, load15 = os.getloadavg()
    except (AttributeError, OSError):
        load1 = load5 = load15 = 0.0
    try:
        uptime_seconds = int(float(_read_text("/proc/uptime").split()[0]))
    except (ValueError, IndexError):
        uptime_seconds = None

    overlay = tailscale_status(config.tailscale_command)
    roles = set(config.roles)
    capabilities = set(config.capabilities)
    capabilities.update({"heartbeat", "resource_metrics"})
    if overlay.get("connected"):
        capabilities.update({"tailscale", "wireguard", "private_network"})
    if config.region.strip().upper() == "CN" or roles & {"ingress_only", "no_egress", "nas"}:
        roles.difference_update({"egress", "provider"})
        capabilities.difference_update({"egress", "provider"})
    if "data" in roles:
        roles.difference_update({"compute", "storage"})
        capabilities.difference_update({"compute", "storage"})

    heartbeat: dict[str, Any] = {
        "cpu_cores": os.cpu_count() or 1,
        "cpu_name": _cpu_name(),
        "load1": round(load1, 3),
        "load5": round(load5, 3),
        "load15": round(load15, 3),
        "tcp_connections": _connection_count(("/proc/net/tcp", "/proc/net/tcp6")),
        "udp_connections": _connection_count(("/proc/net/udp", "/proc/net/udp6")),
        "os_name": _os_name()[:128],
        "kernel_version": platform.release()[:128],
        "architecture": platform.machine()[:32],
        "virtualization": detect_virtualization(),
        "agent_version": VERSION,
        "roles": ",".join(role for role in config.roles if role in roles),
        "capabilities": ",".join(sorted(capabilities)),
    }
    cpu = cpu_usage_percent()
    if cpu is not None:
        heartbeat["cpu_usage_pct"] = cpu
    heartbeat.update({key: value for key, value in memory.items() if key != "memory_available_mb"})
    if disk_volumes:
        total_bytes = sum(v["total_bytes"] for v in disk_volumes)
        avail_bytes = sum(v["available_bytes"] for v in disk_volumes)
        heartbeat["disk_total_gb"] = round(total_bytes / 1024**3, 3)
        heartbeat["disk_used_pct"] = (
            round(max(0, total_bytes - avail_bytes) * 100.0 / total_bytes, 2) if total_bytes else 0.0
        )
    elif disk is not None:
        heartbeat["disk_total_gb"] = round(disk.total / 1024**3, 3)
        heartbeat["disk_used_pct"] = (
            round(max(0, disk.total - disk.free) * 100.0 / disk.total, 2) if disk.total else 0.0
        )
    if uptime_seconds is not None:
        heartbeat["uptime_seconds"] = uptime_seconds
    if config.region:
        heartbeat["region"] = config.region
    if config.ip_address:
        heartbeat["ip_address"] = config.ip_address

    net_bytes = 0
    for line in _read_text("/proc/net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        iface = iface.strip()
        if not iface or iface == "lo" or iface.startswith(("docker", "veth", "br-")):
            continue
        parts = rest.split()
        if len(parts) >= 9:
            try:
                net_bytes += int(parts[0]) + int(parts[8])
            except ValueError:
                pass

    if config.nominal_bandwidth_mbps > 0:
        heartbeat["free_bandwidth_mbps"] = round(config.nominal_bandwidth_mbps, 1)
        heartbeat["packet_loss_pct"] = 0.0

    inventory = {
        "memory_available_mb": memory.get("memory_available_mb"),
        "disk_available_gb": (
            round(sum(v["available_bytes"] for v in disk_volumes) / 1024**3, 3)
            if disk_volumes
            else (round(disk.free / 1024**3, 3) if disk is not None else None)
        ),
        "disk_path": config.disk_path,
        "disk_volumes": disk_volumes,
        "local_address": local_route_address(config.endpoint),
        "tailscale": overlay,
        "nominal_bandwidth_mbps": config.nominal_bandwidth_mbps,
        "net_bytes_total": net_bytes,
    }
    return heartbeat, inventory


def capability_records(heartbeat: dict[str, Any], inventory: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    cpu_total = float(heartbeat.get("cpu_cores") or 0)
    cpu_used_pct = float(heartbeat.get("cpu_usage_pct") or 0)
    memory_total = heartbeat.get("memory_total_mb")
    memory_available = inventory.get("memory_available_mb")
    disk_total = heartbeat.get("disk_total_gb")
    disk_available = inventory.get("disk_available_gb")
    roles = set(_csv(heartbeat.get("roles") or []))
    capabilities = set(_csv(heartbeat.get("capabilities") or []))
    common = {"enabled": True, "source": "vpsaggregation-agent", "observed_at": observed_at}
    records: list[tuple[str, str, dict[str, Any]]] = [
        (
            "compute",
            "cpu",
            {
                **common,
                "capacity_value": cpu_total,
                "available_value": round(cpu_total * max(0.0, 100.0 - cpu_used_pct) / 100.0, 3),
                "unit": "cores",
                "attributes": {"model": heartbeat.get("cpu_name", ""), "load1": heartbeat.get("load1")},
            },
        ),
        (
            "custom",
            "agent",
            {
                **common,
                "attributes": {
                    "version": VERSION,
                    "os": heartbeat.get("os_name", ""),
                    "kernel": heartbeat.get("kernel_version", ""),
                    "architecture": heartbeat.get("architecture", ""),
                    "virtualization": heartbeat.get("virtualization", ""),
                },
            },
        ),
    ]
    if roles & {"data", "nas"}:
        records = [record for record in records if record[0] != "compute"]
    elif memory_total is not None and memory_available is not None:
        records.append(("compute", "memory", {**common, "capacity_value": memory_total, "available_value": memory_available, "unit": "MiB", "attributes": {}}))
    if ("storage" in roles or "nas" in roles) and inventory.get("disk_volumes"):
        for vol in inventory["disk_volumes"]:
            records.append(
                (
                    "storage",
                    str(vol["name"]),
                    {
                        **common,
                        "capacity_value": float(vol["total_gb"]),
                        "available_value": float(vol["available_gb"]),
                        "unit": "GiB",
                        "attributes": {"path": str(vol["path"]), "volume": str(vol["name"])},
                    },
                )
            )
    elif "storage" in roles and disk_total is not None and disk_available is not None:
        records.append(("storage", "root", {**common, "capacity_value": disk_total, "available_value": disk_available, "unit": "GiB", "attributes": {"path": inventory.get("disk_path", "/")}}))
    nominal_bw = float(inventory.get("nominal_bandwidth_mbps") or 0)
    free_bw = heartbeat.get("free_bandwidth_mbps")
    if nominal_bw > 0 and free_bw is not None:
        egress_allowed = (
            str(heartbeat.get("region") or "").strip().upper() != "CN"
            and not roles & {"ingress_only", "no_egress", "nas"}
        )
        for kind in ("egress", "relay"):
            if kind in roles | capabilities and (kind != "egress" or egress_allowed):
                records.append((kind, "bandwidth", {**common, "capacity_value": round(nominal_bw, 1), "available_value": round(float(free_bw), 1), "unit": "Mbps", "attributes": {"egress_allowed": egress_allowed}}))
    overlay = inventory.get("tailscale") or {}
    if overlay.get("available"):
        overlay_attributes = {
            key: value
            for key, value in overlay.items()
            if key != "peer_links"
        }
        records.append(
            (
                "custom",
                "tailscale",
                {
                    **common,
                    "capacity_value": float(overlay.get("peer_count") or 0),
                    "available_value": float(overlay.get("online_peer_count") or 0),
                    "unit": "peers",
                    "enabled": bool(overlay.get("connected")),
                    "attributes": {
                        **overlay_attributes,
                        "local_address": inventory.get("local_address", ""),
                    },
                },
            )
        )
    return records


class NodeAgent:
    def __init__(self, config: AgentConfig, client: Optional[ControlPlaneClient] = None):
        self.config = config
        self.client = client or ControlPlaneClient(config)
        self.store = StateStore(config.state_path)
        self.remote_exec_spool = RemoteExecResultSpool(config.state_path)
        self.state = self.store.load()
        self.stop_event = threading.Event()
        self.last_capability_sync = 0.0
        self.last_link_sync = 0.0

    @property
    def node_token(self) -> str:
        return self.config.node_token or str(self.state.get("node_token", ""))

    @property
    def node_id(self) -> str:
        return self.config.node_id or str(self.state.get("node_id", ""))

    def ensure_enrolled(self, heartbeat: dict[str, Any]) -> None:
        if self.node_token:
            return
        if not self.config.enrollment_key:
            raise AgentError("node token is missing and no enrollment key was configured")
        payload = {
            "name": self.config.node_name or socket.gethostname(),
            "roles": heartbeat.get("roles"),
            "capabilities": heartbeat.get("capabilities"),
        }
        if self.config.node_id:
            payload["node_id"] = self.config.node_id
        if self.config.region:
            payload["region"] = self.config.region
        if self.config.ip_address:
            payload["ip_address"] = self.config.ip_address
        for key in ("cpu_cores", "cpu_name", "memory_total_mb", "disk_total_gb", "os_name", "kernel_version", "architecture", "virtualization", "agent_version"):
            if heartbeat.get(key) is not None:
                payload[key] = heartbeat[key]
        response = self.client.enroll(payload, self.config.enrollment_key)
        node_token = str(response.get("access_token", ""))
        node_id = str(response.get("node_id", ""))
        if not node_token or not node_id:
            raise AgentError("enrollment response did not include node_id and access_token")
        self.state.update({"node_id": node_id, "node_token": node_token, "enrolled_at": datetime.now(timezone.utc).isoformat()})
        self.store.save(self.state)
        LOG.info("node %s enrolled and active", node_id)

    def report_install_result(self, status: str, scheduler: str = "", message: str = "") -> dict[str, Any]:
        if not self.node_token:
            raise AgentError("node token is required to report install result")
        return self.client.report_install_result(status, scheduler, message, self.node_token)

    def sync_capabilities(self, heartbeat: dict[str, Any], inventory: dict[str, Any], force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last_capability_sync < self.config.capability_sync_seconds:
            return
        for capability_type, capability_key, payload in capability_records(heartbeat, inventory):
            self.client.upsert_capability(self.node_id, capability_type, capability_key, payload, self.node_token)
        self.last_capability_sync = now

    def sync_network_links(self, inventory: dict[str, Any], force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last_link_sync < self.config.capability_sync_seconds:
            return
        overlay = inventory.get("tailscale")
        links = overlay.get("peer_links") if isinstance(overlay, dict) else None
        if not isinstance(links, list):
            self.last_link_sync = now
            return
        try:
            for link in links:
                if not isinstance(link, dict) or not isinstance(link.get("payload"), dict):
                    continue
                provider_peer_id = _safe_provider_peer_id(link.get("provider_peer_id"))
                if provider_peer_id is None:
                    continue
                try:
                    self.client.report_provider_network_link(
                        provider_peer_id,
                        link["payload"],
                        self.node_token,
                    )
                except ControlPlaneError as exc:
                    if exc.status_code == 404:
                        LOG.debug("Overlay peer is not bound to a control-plane node")
                    elif exc.status_code == 405:
                        LOG.info("provider-resolved network link API is not available yet")
                    else:
                        LOG.warning("network link sync failed with HTTP status %s", exc.status_code or "unknown")
                except AgentError:
                    LOG.warning("network link sample was rejected before upload")
                except Exception:  # A telemetry failure must not suppress heartbeats.
                    LOG.warning("network link sync failed with an unexpected client error")
        finally:
            self.last_link_sync = now

    def run_claimed_network_probe(self) -> None:
        claim = getattr(self.client, "claim_network_probe", None)
        if not callable(claim):
            return
        try:
            task = claim(self.node_token)
        except ControlPlaneError as exc:
            if exc.status_code in {404, 405}:
                return
            LOG.warning("network probe claim failed with HTTP status %s", exc.status_code or "unknown")
            return
        except Exception:
            LOG.warning("network probe claim failed with an unexpected client error")
            return
        if not task:
            return
        task_id = task.get("task_id") if isinstance(task, dict) else None
        try:
            payload = execute_network_probe(task, self.config.tailscale_command)
            self.client.submit_network_probe(str(task_id), payload, self.node_token)
        except (AgentError, subprocess.SubprocessError):
            LOG.warning("network probe task was rejected or could not be executed")
        except ControlPlaneError as exc:
            LOG.warning("network probe result failed with HTTP status %s", exc.status_code or "unknown")
        except Exception:
            LOG.warning("network probe task failed with an unexpected client error")

    def run_claimed_remote_exec(self) -> None:
        claim = getattr(self.client, "claim_remote_exec", None)
        submit = getattr(self.client, "submit_remote_exec", None)
        if not callable(claim) or not callable(submit) or not self.node_token:
            return

        # Retry durable results before claiming more work.  A successful retry
        # is idempotent server-side; permanent 4xx conflicts are removed so a
        # revoked or expired task cannot block this node forever.
        for path, pending_task_id, pending_result in self.remote_exec_spool.items():
            try:
                submit(pending_task_id, pending_result, self.node_token)
            except ControlPlaneError as exc:
                if exc.status_code in {400, 401, 403, 404, 409, 422}:
                    self.remote_exec_spool.remove(path)
                    LOG.warning(
                        "remote execution result was permanently rejected with HTTP status %s",
                        exc.status_code,
                    )
                    continue
                LOG.warning(
                    "remote execution result retry failed with HTTP status %s",
                    exc.status_code or "unknown",
                )
                return
            except Exception:
                LOG.warning("remote execution result retry failed")
                return
            self.remote_exec_spool.remove(path)

        if self.remote_exec_spool.count() >= self.remote_exec_spool.max_items:
            LOG.warning("remote execution result queue is full; refusing new work")
            return
        try:
            task = claim(self.node_id, self.node_token)
        except ControlPlaneError as exc:
            if exc.status_code in {404, 405}:
                return
            LOG.warning(
                "remote execution claim failed with HTTP status %s",
                exc.status_code or "unknown",
            )
            return
        except Exception:
            LOG.warning("remote execution claim failed")
            return
        if not task:
            return
        task_id = str(task.get("task_id", "")) if isinstance(task, dict) else ""
        try:
            result = validate_remote_exec_result(execute_remote_exec_task(task))
        except AgentError:
            LOG.warning("remote execution task was rejected locally")
            return
        except Exception:
            LOG.warning("remote execution task failed")
            return

        # Persist first, then acknowledge.  If the process or network dies
        # after command completion, the next heartbeat retries the exact same
        # claim-bound result instead of executing the command twice.
        if not self.remote_exec_spool.enqueue(task_id, result):
            LOG.error("remote execution result queue is full; result retained in memory only")
            return
        pending = next(
            (
                item
                for item in self.remote_exec_spool.items()
                if item[1] == task_id and item[2] == result
            ),
            None,
        )
        if pending is None:
            LOG.error("remote execution result could not be read back from the durable queue")
            return
        try:
            submit(task_id, result, self.node_token)
        except ControlPlaneError as exc:
            if exc.status_code in {400, 401, 403, 404, 409, 422}:
                self.remote_exec_spool.remove(pending[0])
                LOG.warning(
                    "remote execution result was permanently rejected with HTTP status %s",
                    exc.status_code,
                )
                return
            LOG.warning(
                "remote execution result was queued after HTTP status %s",
                exc.status_code or "unknown",
            )
            return
        except Exception:
            LOG.warning("remote execution result was queued for retry")
            return
        self.remote_exec_spool.remove(pending[0])

    def run_once(self, force_capability_sync: bool = False) -> dict[str, Any]:
        heartbeat, inventory = collect_inventory(self.config)
        self.ensure_enrolled(heartbeat)
        previous_rtt = self.state.get("last_rtt_ms")
        if isinstance(previous_rtt, (int, float)):
            heartbeat["rtt_ms"] = round(float(previous_rtt), 2)
        now_mono = time.time()
        nominal_bw = float(inventory.get("nominal_bandwidth_mbps") or 0)
        cur_bytes = inventory.get("net_bytes_total")
        prev_bytes = self.state.get("last_net_bytes")
        prev_ts = self.state.get("last_net_ts")
        if nominal_bw > 0 and isinstance(cur_bytes, int) and isinstance(prev_bytes, int) and isinstance(prev_ts, (int, float)):
            dt = now_mono - float(prev_ts)
            if dt >= 1.0 and cur_bytes >= prev_bytes:
                used_mbps = ((cur_bytes - prev_bytes) * 8.0) / (dt * 1_000_000.0)
                heartbeat["free_bandwidth_mbps"] = round(max(1.0, nominal_bw - used_mbps), 1)
        response, elapsed_ms = self.client.heartbeat(heartbeat, self.node_token)
        self.state.update({
            "node_id": str(response.get("node_id") or self.node_id),
            "node_token": self.node_token,
            "last_rtt_ms": round(elapsed_ms, 2),
            "last_net_bytes": cur_bytes,
            "last_net_ts": now_mono,
            "last_heartbeat_at": datetime.now(timezone.utc).isoformat(),
        })
        self.store.save(self.state)
        self.sync_network_links(inventory, force=force_capability_sync)
        self.run_claimed_network_probe()
        self.run_claimed_remote_exec()
        try:
            self.sync_capabilities(heartbeat, inventory, force=force_capability_sync)
        except ControlPlaneError as exc:
            if exc.status_code in {404, 405}:
                LOG.info("structured capability API is not available yet")
            else:
                LOG.warning("capability sync failed: %s", exc)
        return response

    def run_forever(self) -> None:
        failures = 0
        while not self.stop_event.is_set():
            try:
                response = self.run_once()
                failures = 0
                LOG.info("heartbeat accepted for %s (%s)", response.get("node_id", self.node_id), response.get("status", "unknown"))
                delay = self.config.interval_seconds
            except AgentError as exc:
                failures += 1
                maximum = min(300.0, self.config.interval_seconds * (2 ** min(failures, 5)))
                delay = max(self.config.interval_seconds, maximum * random.uniform(0.75, 1.0))
                LOG.error("heartbeat failed: %s; retrying in %.1fs", exc, delay)
            self.stop_event.wait(delay)

    def stop(self) -> None:
        self.stop_event.set()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VPSAggregation node agent")
    parser.add_argument("--config", default=os.environ.get("VPSAGG_CONFIG", DEFAULT_CONFIG_PATH))
    parser.add_argument("--once", action="store_true", help="send one heartbeat and exit")
    parser.add_argument("--print-inventory", action="store_true", help="print non-secret local inventory and exit")
    parser.add_argument(
        "--report-install-result",
        choices=("success", "failed"),
        default="",
        help="report installer outcome to /api/nodes/install-result and exit",
    )
    parser.add_argument("--scheduler", default="", help="scheduler name for --report-install-result")
    parser.add_argument("--install-message", default="", help="message for --report-install-result")
    parser.add_argument("--log-level", default=os.environ.get("VPSAGG_LOG_LEVEL", "INFO"))
    parser.add_argument("--version", action="version", version=VERSION)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = AgentConfig.load(args.config)
        if args.print_inventory:
            heartbeat, inventory = collect_inventory(config)
            print(json.dumps({"heartbeat": heartbeat, "inventory": inventory}, ensure_ascii=False, indent=2))
            return 0
        agent = NodeAgent(config)
        if args.report_install_result:
            agent.report_install_result(
                args.report_install_result,
                scheduler=args.scheduler,
                message=args.install_message,
            )
            LOG.info("install result reported: %s (%s)", args.report_install_result, args.scheduler or "unknown")
            return 0
        if args.once:
            response = agent.run_once(force_capability_sync=True)
            LOG.info("heartbeat accepted for %s (%s)", response.get("node_id", agent.node_id), response.get("status", "unknown"))
            return 0

        def stop_agent(_signum: int, _frame: Any) -> None:
            LOG.info("shutdown requested")
            agent.stop()

        signal.signal(signal.SIGTERM, stop_agent)
        signal.signal(signal.SIGINT, stop_agent)
        agent.run_forever()
        return 0
    except AgentError as exc:
        LOG.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
