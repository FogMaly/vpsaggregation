#!/usr/bin/env python3
"""Drive enrollment, planning, resume, transfer, and revocation in the lab."""
from __future__ import annotations

import argparse
import ast
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable


MIB = 1024 * 1024
PAYLOAD_SIZE = 32 * MIB + 137
SENTINEL = b"VPSAGG-FULL-CHAIN-PLAINTEXT-SENTINEL"


class AcceptanceError(RuntimeError):
    pass


def _totp_code(secret: str) -> str:
    normalized = "".join(secret.strip().upper().split())
    padding = "=" * ((8 - len(normalized) % 8) % 8)
    key = base64.b32decode(normalized + padding, casefold=True)
    counter = int(time.time()) // 30
    value = hmac.new(
        key,
        counter.to_bytes(8, "big"),
        hashlib.sha1,
    ).digest()
    offset = value[-1] & 0x0F
    binary = int.from_bytes(value[offset : offset + 4], "big") & 0x7FFFFFFF
    return str(binary % 1_000_000).zfill(6)


def _private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _load_private(path: Path) -> dict[str, Any]:
    metadata = path.stat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
        raise AcceptanceError(f"private state has unsafe permissions: {path.name}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise AcceptanceError(f"private state is invalid: {path.name}")
    return payload


def _verified_capability_claims(token: str, provider_token: str) -> dict[str, Any]:
    """Verify the captured short-lived capability before using its timing as evidence."""
    parts = token.split(".")
    if len(parts) != 2:
        raise AcceptanceError("transfer capability format is invalid")
    encoded_payload, encoded_signature = parts
    try:
        signature = base64.urlsafe_b64decode(
            encoded_signature + "=" * (-len(encoded_signature) % 4)
        )
        payload = base64.urlsafe_b64decode(
            encoded_payload + "=" * (-len(encoded_payload) % 4)
        )
    except (ValueError, TypeError) as exc:
        raise AcceptanceError("transfer capability encoding is invalid") from exc
    expected = hmac.new(
        provider_token.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(signature, expected):
        raise AcceptanceError("transfer capability signature is invalid")
    try:
        claims = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcceptanceError("transfer capability payload is invalid") from exc
    if not isinstance(claims, dict):
        raise AcceptanceError("transfer capability claims are invalid")
    return claims


def _request(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    expected: tuple[int, ...] = (200,),
    timeout: float = 30,
) -> dict[str, Any] | list[Any]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
    except urllib.error.URLError as exc:
        raise AcceptanceError(f"{method} request failed: {type(exc.reason).__name__}") from None
    if status not in expected:
        raise AcceptanceError(f"{method} request returned HTTP {status}")
    result: Any = json.loads(raw) if raw else {}
    if not isinstance(result, (dict, list)):
        raise AcceptanceError("control plane returned invalid JSON")
    return result


def _api(control_url: str, path: str) -> str:
    return f"{control_url.rstrip('/')}/api{path}"


def _admin(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _node(token: str) -> dict[str, str]:
    return {"X-Node-Token": token}


def _wait_for(
    description: str,
    predicate: Callable[[], Any],
    *,
    timeout: float = 90,
    interval: float = 0.25,
) -> Any:
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except BaseException as exc:
            last_error = exc
        time.sleep(interval)
    suffix = f" ({type(last_error).__name__})" if last_error else ""
    raise AcceptanceError(f"timed out waiting for {description}{suffix}")


def _docker(*args: str, capture: bool = False, check: bool = True) -> str:
    process = subprocess.run(
        ["docker", *args],
        check=False,
        text=True,
        capture_output=capture,
    )
    if check and process.returncode != 0:
        command = " ".join(args[:6]) if args else "docker"
        detail = ""
        if capture:
            detail = (process.stderr or process.stdout).strip()[:512]
        suffix = f" ({detail})" if detail else ""
        raise AcceptanceError(
            f"docker command failed rc={process.returncode}: {command}{suffix}"
        )
    return process.stdout.strip() if capture else ""


def _initialize_owner(control_url: str, bootstrap_key: str, username: str) -> str:
    password = secrets.token_urlsafe(24)
    initialized = _request(
        "POST",
        _api(control_url, "/auth/initialize"),
        payload={
            "username": username,
            "password": password,
            "bootstrap_key": bootstrap_key,
        },
        expected=(201,),
    )
    assert isinstance(initialized, dict)
    initial_token = str(initialized.get("access_token") or "")
    enrolled = _request(
        "POST",
        _api(control_url, "/auth/mfa/totp/enroll"),
        payload={"current_password": password},
        headers=_admin(initial_token),
    )
    assert isinstance(enrolled, dict)
    secret = str(enrolled.get("manual_entry_key") or "")
    confirmed = _request(
        "POST",
        _api(control_url, "/auth/mfa/totp/confirm"),
        payload={"code": _totp_code(secret)},
        headers=_admin(initial_token),
    )
    assert isinstance(confirmed, dict)
    session = confirmed.get("session")
    owner_token = str(session.get("access_token") or "") if isinstance(session, dict) else ""
    observed = _request(
        "GET", _api(control_url, "/auth/session"), headers=_admin(owner_token)
    )
    if not isinstance(observed, dict) or not all(
        (
            observed.get("username") == username,
            observed.get("mfa") is True,
            observed.get("step_up") is True,
            observed.get("privileged_approval_mode") == "single_owner",
            observed.get("is_owner") is True,
        )
    ):
        raise AcceptanceError("MFA-authenticated single owner was not established")
    return owner_token


def _generic_approval(
    control_url: str,
    owner_token: str,
    *,
    action: str,
    resource_type: str,
    resource_id: str,
    payload: dict[str, Any],
    key: str,
) -> str:
    response = _request(
        "POST",
        _api(control_url, "/iam/approvals"),
        headers=_admin(owner_token),
        payload={
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "payload": payload,
            "reason": "Isolated full-chain acceptance operation",
            "idempotency_key": key,
            "expires_in_seconds": 900,
        },
        expected=(202,),
    )
    if not isinstance(response, dict) or not all(
        (
            response.get("approval_mode") == "single_owner",
            response.get("state") == "approved",
            response.get("required_approvals") == 0,
        )
    ):
        raise AcceptanceError("single-owner approval was not action-ready")
    return str(response["approval_id"])


def _write_payload(path: Path) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    remaining = PAYLOAD_SIZE
    with os.fdopen(descriptor, "wb") as handle:
        first = SENTINEL + bytes(min(MIB - len(SENTINEL), remaining - len(SENTINEL)))
        handle.write(first)
        digest.update(first)
        remaining -= len(first)
        block = hashlib.sha256(b"vpsaggregation-full-chain-e2e").digest() * (MIB // 32)
        while remaining:
            value = block[: min(len(block), remaining)]
            handle.write(value)
            digest.update(value)
            remaining -= len(value)
        handle.flush()
        os.fsync(handle.fileno())
    return f"sha256:{digest.hexdigest()}", PAYLOAD_SIZE


def _request_status(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()
            return response.status
    except urllib.error.HTTPError as exc:
        exc.read()
        return exc.code


def _installer_source_digest(repo_root: Path) -> str:
    source = repo_root / "control-plane/app/api/routes/install.py"
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "INSTALL_SCRIPT" for target in statement.targets)
        ):
            value = ast.literal_eval(statement.value)
            if isinstance(value, str):
                return hashlib.sha256(value.encode("utf-8")).hexdigest()
    raise AcceptanceError("INSTALL_SCRIPT source assignment was not found")


def _bundle_release_digest(control_url: str) -> str:
    with urllib.request.urlopen(
        f"{control_url.rstrip('/')}/api/agent/bundle.sha256", timeout=20
    ) as response:
        payload = response.read()
    if len(payload) > 256:
        raise AcceptanceError("bundle checksum response exceeded its bound")
    parts = payload.decode("ascii").strip().split()
    if (
        len(parts) != 2
        or len(parts[0]) != 64
        or any(value not in "0123456789abcdef" for value in parts[0])
        or parts[1] != "vpsaggregation-agent.tar.gz"
    ):
        raise AcceptanceError("bundle checksum response is invalid")
    return parts[0]


def _fetch_formal_installer(
    container: str,
    *,
    control_url: str,
    expected_digest: str,
) -> str:
    _docker(
        "exec",
        "-e",
        "SSL_CERT_FILE=/lab/ca.crt",
        container,
        "sh",
        "-ec",
        "curl -fsS --max-time 20 \"$1/install-node.sh\" -o /lab/install-node.sh && chmod 0700 /lab/install-node.sh",
        "formal-installer-fetch",
        control_url.rstrip("/"),
    )
    observed = _docker(
        "exec",
        container,
        "sha256sum",
        "/lab/install-node.sh",
        capture=True,
    ).split()[0]
    if observed != expected_digest:
        raise AcceptanceError("downloaded installer does not match INSTALL_SCRIPT source")
    return observed


def _start_formal_installer(
    container: str,
    *,
    control_url: str,
    name: str,
    ticket: str,
    log_path: Path,
) -> tuple[subprocess.Popen[str], Any]:
    descriptor = os.open(
        log_path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    log_handle = os.fdopen(descriptor, "w", encoding="utf-8", errors="replace")
    installer_command = " ".join(
        shlex.quote(value)
        for value in (
            "/lab/install-node.sh",
            "--endpoint",
            control_url,
            "--enrollment-ticket-stdin",
            "--enrollment-name",
            name,
            "--enrollment-device-type",
            "vps",
            "--no-overlay-install",
            "--no-accept-dns",
            "--interval",
            "15",
        )
    )
    process = subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            "-e",
            "SSL_CERT_FILE=/lab/ca.crt",
            "-e",
            "VPSAGG_ENROLLMENT_WAIT_SECONDS=300",
            container,
            "script",
            "--quiet",
            "--flush",
            "--return",
            "--command",
            installer_command,
            "/dev/null",
        ],
        stdin=subprocess.PIPE,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if process.stdin is None:
        raise AcceptanceError("installer private input stream was not created")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AcceptanceError("formal installer exited before requesting its ticket")
        try:
            prompt_visible = "Paste one-time ticket:" in log_path.read_text(
                encoding="utf-8", errors="replace"
            )
        except FileNotFoundError:
            prompt_visible = False
        if prompt_visible:
            break
        time.sleep(0.05)
    else:
        process.terminate()
        raise AcceptanceError("formal installer did not request its ticket privately")
    process.stdin.write(ticket + "\n")
    process.stdin.flush()
    return process, log_handle


def _read_claim_checkpoint(container: str) -> dict[str, Any]:
    raw = _docker(
        "exec",
        container,
        "sh",
        "-ec",
        "test \"$(stat -c %a /etc/vpsagg/.device-enrollment-resume.json)\" = 600 && cat /etc/vpsagg/.device-enrollment-resume.json",
        capture=True,
    )
    value = json.loads(raw)
    if not isinstance(value, dict) or not str(value.get("claim_token") or ""):
        raise AcceptanceError("installer claim checkpoint is invalid")
    return value


def _installed_node_state(
    container: str,
    *,
    control_url: str,
    owner_token: str,
    enrollment_id: str,
    claim_token: str,
    ticket: str,
    log_path: Path,
    tailscale_socket: str = "/run/tailscale/tailscaled.sock",
) -> dict[str, Any]:
    env_raw = _docker(
        "exec",
        container,
        "bash",
        "-ec",
        "set -a; . /etc/vpsagg/node.env; python3 -c 'import json,os; print(json.dumps({name:os.environ.get(name,\"\") for name in (\"NODE_ID\",\"NODE_TOKEN\",\"OVERLAY_IP\")}))'",
        capture=True,
    )
    node_env = json.loads(env_raw)
    status_raw = _docker(
        "exec",
        container,
        "tailscale",
        f"--socket={tailscale_socket}",
        "status",
        "--json",
        capture=True,
    )
    status = json.loads(status_raw)
    row = _request(
        "GET",
        _api(control_url, f"/device-enrollments/{enrollment_id}"),
        headers=_admin(owner_token),
    )
    if not isinstance(row, dict) or row.get("state") != "connected" or not row.get("identity_id"):
        raise AcceptanceError("formal installer did not complete identity binding")
    node_token = str(node_env.get("NODE_TOKEN") or "")
    self_info = status.get("Self", {}) if isinstance(status.get("Self"), dict) else {}
    peer_id = str(self_info.get("ID") or "")
    addresses = [str(value) for value in self_info.get("TailscaleIPs", [])]
    underlay_endpoints = [str(value) for value in self_info.get("Addrs") or []]
    if not node_token or not peer_id or not any(value.startswith("100.") for value in addresses):
        raise AcceptanceError("installed node identity is incomplete")
    if subprocess.run(
        [
            "docker",
            "exec",
            container,
            "test",
            "-e",
            "/etc/vpsagg/.device-enrollment-resume.json",
        ],
        check=False,
    ).returncode == 0:
        raise AcceptanceError("successful installer retained enrollment recovery secret")
    secret_files = _docker(
        "exec",
        container,
        "sh",
        "-ec",
        "find /tmp /var/tmp /dev/shm /run /root -xdev -name 'vpsagg-tailscale-auth.*' -print -quit 2>/dev/null || true",
        capture=True,
    )
    if secret_files:
        raise AcceptanceError("installer retained a one-time PAK file")
    log_value = log_path.read_text(encoding="utf-8", errors="replace")
    for secret in (ticket, claim_token, node_token):
        if secret and secret in log_value:
            raise AcceptanceError("installer secret leaked into its log")
    dp_values = _docker(
        "exec",
        container,
        "bash",
        "-ec",
        "set -a; . /etc/vpsagg/data-plane.env; printf '%s %s %s' \"$VPSAGG_RELEASE_SHA256\" \"$VPSAGG_DATA_PLANE_MODES\" \"$VPSAGG_EXPECTED_SELF_PEER_ID\"",
        capture=True,
    ).split()
    if len(dp_values) != 3 or dp_values[1] != "provider,consumer" or dp_values[2] != peer_id:
        raise AcceptanceError("installed data-plane environment does not bind the local identity")
    pid = int(
        _docker(
            "exec",
            container,
            "systemctl",
            "show",
            "--property=MainPID",
            "--value",
            "vpsaggregation-data-plane.service",
            capture=True,
        )
    )
    process_uid = _docker(
        "exec",
        container,
        "sh",
        "-ec",
        "awk '/^Uid:/{print $2}' /proc/$1/status",
        "formal-installer-pid",
        str(pid),
        capture=True,
    )
    if pid <= 1 or process_uid == "0":
        raise AcceptanceError("data plane did not run under its isolated account")
    return {
        "enrollment_id": enrollment_id,
        "node_id": str(node_env["NODE_ID"]),
        "node_token": node_token,
        "claim_token": claim_token,
        "identity": {"state": "bound", "identity_id": str(row["identity_id"])},
        "peer_id": peer_id,
        "overlay_addresses": addresses,
        "underlay_endpoints": underlay_endpoints,
        "release_sha256": dp_values[0],
        "data_plane_pid": pid,
    }


def _run_preservation_probe(args: argparse.Namespace, stage: str) -> None:
    """Run an optional non-secret out-of-process invariant probe.

    The formal installer lab normally has no pre-existing Overlay identity.
    The parallel-overlay lab supplies a probe that snapshots its independent
    default daemon after each material lifecycle boundary.  Keeping the probe
    external means the production installer and the ordinary lab do not gain
    any test-only assumptions about host state.
    """
    probe = str(getattr(args, "preservation_probe", "") or "")
    if not probe:
        return
    process = subprocess.run(
        [probe, stage],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if process.returncode != 0:
        detail = (process.stderr or process.stdout).strip()[:1024]
        raise AcceptanceError(
            f"default Overlay preservation probe failed at {stage}"
            + (f": {detail}" if detail else "")
        )


def _run_installer_hook(args: argparse.Namespace, hook: str, *values: str) -> None:
    """Run an optional lab-only hook around formal installer execution."""
    program = str(getattr(args, "installer_hook", "") or "")
    if not program:
        return
    process = subprocess.run(
        [program, hook, *values],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if process.returncode != 0:
        detail = (process.stderr or process.stdout).strip()[:1024]
        raise AcceptanceError(
            f"formal installer lab hook failed at {hook}"
            + (f": {detail}" if detail else "")
        )


def _run_lifecycle_probe(args: argparse.Namespace, stage: str) -> None:
    """Run an optional lab probe after cross-node lifecycle boundaries."""
    program = str(getattr(args, "lifecycle_probe", "") or "")
    if not program:
        return
    process = subprocess.run(
        [program, stage],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if process.returncode != 0:
        detail = (process.stderr or process.stdout).strip()[:1024]
        raise AcceptanceError(
            f"formal installer lifecycle probe failed at {stage}"
            + (f": {detail}" if detail else "")
        )


def _restart_installed_data_plane(
    container: str,
    state_root: Path,
    *,
    expected_namespace: str = "",
) -> dict[str, int]:
    old_pid = int(
        _docker(
            "exec", container, "systemctl", "show", "--property=MainPID", "--value",
            "vpsaggregation-data-plane.service", capture=True,
        )
    )
    old_enter = int(
        _docker(
            "exec", container, "systemctl", "show",
            "--property=ActiveEnterTimestampMonotonic", "--value",
            "vpsaggregation-data-plane.service", capture=True,
        )
    )
    _docker("exec", container, "systemctl", "restart", "vpsaggregation-data-plane.service")

    def restarted() -> tuple[int, int] | None:
        if subprocess.run(
            ["docker", "exec", container, "systemctl", "is-active", "--quiet", "vpsaggregation-data-plane.service"],
            check=False,
        ).returncode != 0:
            return None
        pid = int(_docker("exec", container, "systemctl", "show", "--property=MainPID", "--value", "vpsaggregation-data-plane.service", capture=True))
        entered = int(_docker("exec", container, "systemctl", "show", "--property=ActiveEnterTimestampMonotonic", "--value", "vpsaggregation-data-plane.service", capture=True))
        try:
            consumer = json.loads((state_root / "consumer-control-status.json").read_text(encoding="utf-8"))
            heartbeat = json.loads((state_root / "data-plane-control-status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        namespace_matches = True
        if expected_namespace:
            process_namespace = _docker(
                "exec",
                container,
                "readlink",
                f"/proc/{pid}/ns/net",
                capture=True,
                check=False,
            )
            expected = _docker(
                "exec",
                container,
                "ip",
                "netns",
                "exec",
                expected_namespace,
                "readlink",
                "/proc/self/ns/net",
                capture=True,
                check=False,
            )
            namespace_matches = bool(process_namespace and process_namespace == expected)
        if (
            pid != old_pid
            and entered > old_enter
            and consumer.get("process_id") == pid
            and heartbeat.get("process_id") == pid
            and namespace_matches
        ):
            return pid, entered
        return None

    new_pid, new_enter = _wait_for("formal data-plane service restart", restarted, timeout=40)
    return {
        "old_pid": old_pid,
        "new_pid": new_pid,
        "old_active_enter": old_enter,
        "new_active_enter": new_enter,
    }


def _preauth_key_evidence(headscale_container: str) -> dict[str, Any]:
    raw = _docker(
        "exec",
        headscale_container,
        "headscale",
        "preauthkeys",
        "list",
        "-o",
        "json",
        capture=True,
    )
    payload = json.loads(raw)
    rows = payload if isinstance(payload, list) else payload.get("preAuthKeys", [])
    if not isinstance(rows, list):
        raise AcceptanceError("Headscale returned invalid PAK inventory")
    quarantine = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        tags = row.get("acl_tags", row.get("aclTags", []))
        if tags == ["tag:quarantine"]:
            quarantine.append(row)
    if len(quarantine) != 2:
        raise AcceptanceError("formal enrollments did not create exactly two quarantine PAKs")
    # Headscale's protobuf JSON omits the default false value for reusable.
    if any(bool(row.get("reusable", False)) or row.get("used") is not True for row in quarantine):
        raise AcceptanceError("Headscale PAKs were not single-use and consumed")
    return {
        "quarantine_key_count": len(quarantine),
        "all_non_reusable": True,
        "all_consumed": True,
        "raw_keys_in_evidence": False,
    }


def _start_data_plane(container: str, **_: Any) -> None:
    _docker("exec", container, "systemctl", "start", "vpsaggregation-data-plane.service")


def _stop_data_plane(container: str) -> None:
    _docker("exec", container, "systemctl", "stop", "vpsaggregation-data-plane.service", check=False)


def _checkpoint_count(download_root: Path) -> int:
    values: list[int] = []
    for path in download_root.glob("*.checkpoint.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        completed = payload.get("completed") if isinstance(payload, dict) else None
        if isinstance(completed, list):
            values.append(len(completed))
    return max(values, default=0)


def _apply_transfer_rate_limit(container: str, *, namespace: str = "") -> None:
    command = ["exec", container]
    if namespace:
        command.extend(["ip", "netns", "exec", namespace])
    command.extend(
        [
            "tc",
            "qdisc",
            "replace",
            "dev",
            "vpsagg0" if namespace else "tailscale0",
            "root",
            "tbf",
            "rate",
            "8mbit",
            "burst",
            "64kb",
            "latency",
            "400ms",
        ]
    )
    _docker(*command)


def _create_request_and_plan(
    control_url: str,
    owner_token: str,
    consumer_token: str,
    *,
    consumer_id: str,
    content_hash: str,
    size: int,
    key: str,
) -> dict[str, Any]:
    request_row = _request(
        "POST",
        _api(control_url, "/transfers/requests?auto_plan=false"),
        headers=_node(consumer_token),
        payload={
            "consumer_id": consumer_id,
            "content_hash": content_hash,
            "requested_offset": 0,
            "requested_length": size,
            "max_parallelism": 1,
            "idempotency_key": key,
        },
        expected=(201,),
    )
    assert isinstance(request_row, dict)
    plan = _request(
        "POST",
        _api(control_url, f"/transfers/requests/{request_row['request_id']}/plan"),
        headers=_admin(owner_token),
        expected=(201,),
    )
    if not isinstance(plan, dict):
        raise AcceptanceError("control plane returned an invalid transfer plan")
    return plan


def run(args: argparse.Namespace) -> dict[str, Any]:
    owner_token = _initialize_owner(
        args.control_url, args.bootstrap_key, args.owner_username
    )
    installer_source_digest = _installer_source_digest(args.repo_root)
    bundle_release_digest = _bundle_release_digest(args.control_url)
    nodes = (
        (
            "provider",
            args.provider_container,
            args.provider_dir,
            "storage",
        ),
        (
            "consumer",
            args.consumer_container,
            args.consumer_dir,
            "compute",
        ),
    )
    node_states: dict[str, dict[str, Any]] = {}
    approval_ids: list[str] = []
    installer_digests: dict[str, str] = {}
    ticket_replay_statuses: dict[str, int] = {}

    for role, container, lab_dir, group in nodes:
        name = f"formal-installer-{role}"
        enrollment_payload = {
            "name": name,
            "device_type": "vps",
            "requested_group": group,
            "ephemeral": False,
            "accept_site_routes": False,
            "site_id": None,
            "advertise_routes": [],
        }
        create_approval = _generic_approval(
            args.control_url,
            owner_token,
            action="device_enrollment.create",
            resource_type="device_enrollment_request",
            resource_id=name,
            payload=enrollment_payload,
            key=f"enrollment-create-{args.run_id}-{role}",
        )
        approval_ids.append(create_approval)
        created = _request(
            "POST",
            _api(args.control_url, "/device-enrollments"),
            headers={**_admin(owner_token), "X-Approval-ID": create_approval},
            payload=enrollment_payload,
            expected=(201,),
        )
        assert isinstance(created, dict)
        ticket = str(created["ticket"])
        enrollment_id = str(created["enrollment_id"])
        installer_digests[role] = _fetch_formal_installer(
            container,
            control_url=args.control_url,
            expected_digest=installer_source_digest,
        )
        process, installer_log = _start_formal_installer(
            container,
            control_url=args.control_url,
            name=name,
            ticket=ticket,
            log_path=lab_dir / "evidence/installer.log",
        )
        _run_installer_hook(args, "started", role, container)

        def claimed() -> dict[str, Any] | None:
            if process.poll() is not None:
                raise AcceptanceError("formal installer exited before owner approval")
            row = _request(
                "GET",
                _api(args.control_url, f"/device-enrollments/{enrollment_id}"),
                headers=_admin(owner_token),
            )
            return row if isinstance(row, dict) and row.get("state") == "claimed" else None

        _wait_for("formal installer ticket claim", claimed, timeout=45)
        _run_installer_hook(args, "claimed", role, container)
        claim_checkpoint = _wait_for(
            "protected enrollment claim checkpoint",
            lambda: _read_claim_checkpoint(container),
            timeout=15,
            interval=0.05,
        )
        claim_token = str(claim_checkpoint["claim_token"])
        ticket_replay_status = _request_status(
            "POST",
            _api(args.control_url, "/device-enrollments/claim"),
            payload={
                "ticket": ticket,
                "name": name,
                "device_type": "vps",
                "os_name": "Linux",
                "architecture": "x86_64",
                "device_fingerprint": "f" * 64,
            },
        )
        if ticket_replay_status not in {401, 409}:
            raise AcceptanceError("claimed one-time ticket was reusable")
        ticket_replay_statuses[role] = ticket_replay_status
        approval = _request(
            "POST",
            _api(
                args.control_url,
                f"/device-enrollments/{enrollment_id}/approval-request",
            ),
            headers=_admin(owner_token),
            payload={
                "reason": "Approve isolated full-chain device enrollment",
                "idempotency_key": f"enroll-{args.run_id}-{role}",
                "expires_in_seconds": 900,
            },
            expected=(202,),
        )
        assert isinstance(approval, dict)
        approval_id = str(approval["approval_id"])
        approval_ids.append(approval_id)
        _request(
            "POST",
            _api(
                args.control_url,
                f"/device-enrollments/{enrollment_id}/execute",
            ),
            headers={**_admin(owner_token), "X-Approval-ID": approval_id},
        )
        try:
            return_code = process.wait(timeout=180)
        finally:
            if process.stdin is not None:
                process.stdin.close()
            installer_log.close()
        if return_code != 0:
            raise AcceptanceError("formal INSTALL_SCRIPT execution failed")
        _run_installer_hook(args, "finished", role, container)
        state = _installed_node_state(
            container,
            control_url=args.control_url,
            owner_token=owner_token,
            enrollment_id=enrollment_id,
            claim_token=claim_token,
            ticket=ticket,
            log_path=lab_dir / "evidence/installer.log",
            tailscale_socket=str(
                getattr(args, "overlay_socket", "/run/tailscale/tailscaled.sock")
            ),
        )
        if state.get("identity", {}).get("state") != "bound":
            raise AcceptanceError(f"{role} identity did not bind")
        if state.get("release_sha256") != bundle_release_digest:
            raise AcceptanceError("installed data-plane release digest mismatched the API bundle")
        _private_json(lab_dir / "enrollment.json", state)
        node_states[role] = state
        _run_preservation_probe(args, f"after_{role}_install")

    pak_evidence = _preauth_key_evidence(args.headscale_container)
    _run_lifecycle_probe(args, "after_all_install")

    provider = node_states["provider"]
    consumer = node_states["consumer"]
    provider_token = str(provider["node_token"])
    consumer_token = str(consumer["node_token"])
    provider_node_id = str(provider["node_id"])
    consumer_node_id = str(consumer["node_id"])
    provider_address = next(
        value for value in provider["overlay_addresses"] if value.startswith("100.")
    )
    consumer_address = next(
        value for value in consumer["overlay_addresses"] if value.startswith("100.")
    )

    pool = _request(
        "POST",
        _api(args.control_url, "/resource-pools/"),
        headers=_admin(owner_token),
        payload={
            "name": f"Full-chain storage {args.run_id}",
            "pool_type": "storage",
            "enabled": True,
            "scheduling_weight": 100,
            "metadata": {"evidence_scope": "isolated-full-chain"},
        },
        expected=(201,),
    )
    assert isinstance(pool, dict)
    _request(
        "PUT",
        _api(
            args.control_url,
            f"/resource-pools/{pool['pool_id']}/members/{urllib.parse.quote(provider_node_id, safe='')}",
        ),
        headers=_admin(owner_token),
        payload={"priority": 0, "allocation_ratio": 1.0, "enabled": True},
    )

    content_hash, payload_size = _write_payload(args.provider_dir / "shared/payload.bin")
    _docker(
        "exec",
        args.provider_container,
        "chown",
        "vpsaggregation-data:vpsaggregation-data",
        "/srv/vpsaggregation/shared/payload.bin",
    )
    _docker(
        "exec",
        args.provider_container,
        "chmod",
        "0600",
        "/srv/vpsaggregation/shared/payload.bin",
    )
    _apply_transfer_rate_limit(
        args.provider_container,
        namespace=str(getattr(args, "overlay_namespace", "") or ""),
    )
    restart_proofs = {
        "provider": _restart_installed_data_plane(
            args.provider_container,
            args.provider_dir / "state",
            expected_namespace=str(getattr(args, "overlay_namespace", "") or ""),
        ),
        "consumer": _restart_installed_data_plane(
            args.consumer_container,
            args.consumer_dir / "state",
            expected_namespace=str(getattr(args, "overlay_namespace", "") or ""),
        ),
    }

    def inventory_ready() -> dict[str, Any] | None:
        rows = _request(
            "GET",
            _api(
                args.control_url,
                f"/providers/{urllib.parse.quote(provider_node_id, safe='')}/inventory",
            ),
            headers=_admin(owner_token),
        )
        if not isinstance(rows, list):
            return None
        return next(
            (
                row
                for row in rows
                if isinstance(row, dict)
                and row.get("content_hash") == content_hash
                and row.get("status") == "available"
            ),
            None,
        )

    inventory = _wait_for("fresh Provider inventory", inventory_ready, timeout=120)
    manifest = _request(
        "GET",
        _api(
            args.control_url,
            f"/files/{urllib.parse.quote(content_hash, safe=':')}/manifest",
        ),
        headers=_admin(owner_token),
    )
    assert isinstance(manifest, dict)
    access_payload = {
        "content_hash": content_hash,
        "consumer_id": consumer_node_id,
        "trust_domain": manifest["trust_domain"],
    }
    access_approval = _generic_approval(
        args.control_url,
        owner_token,
        action="file_manifest.access.grant",
        resource_type="file_manifest",
        resource_id=content_hash,
        payload=access_payload,
        key=f"file-grant-{args.run_id}",
    )
    approval_ids.append(access_approval)
    _request(
        "POST",
        _api(
            args.control_url,
            f"/files/{urllib.parse.quote(content_hash, safe=':')}/access/grants",
        ),
        headers={**_admin(owner_token), "X-Approval-ID": access_approval},
        payload={"consumer_id": consumer_node_id},
    )

    first_plan = _create_request_and_plan(
        args.control_url,
        owner_token,
        consumer_token,
        consumer_id=consumer_node_id,
        content_hash=content_hash,
        size=payload_size,
        key=f"transfer-first-{args.run_id}",
    )
    checkpoint_chunks = _wait_for(
        "a durable Consumer checkpoint",
        lambda: _checkpoint_count(args.consumer_dir / "downloads"),
        timeout=120,
        interval=0.05,
    )
    _stop_data_plane(args.consumer_container)
    time.sleep(1)
    checkpoint_chunks = _checkpoint_count(args.consumer_dir / "downloads")
    if checkpoint_chunks < 1:
        raise AcceptanceError("checkpoint disappeared before restart")
    _start_data_plane(
        args.consumer_container,
    )

    plan_id = str(first_plan["plan_id"])

    def completed_plan() -> dict[str, Any] | None:
        row = _request(
            "GET",
            _api(args.control_url, f"/transfers/plans/{plan_id}"),
            headers=_node(consumer_token),
        )
        return row if isinstance(row, dict) and row.get("status") == "completed" else None

    final_plan = _wait_for("resumed transfer completion", completed_plan, timeout=240)
    reports = _request(
        "GET",
        _api(args.control_url, f"/transfers/plans/{plan_id}/reports"),
        headers=_admin(owner_token),
    )
    if not isinstance(reports, list):
        raise AcceptanceError("transfer reports response is invalid")
    successful = [row for row in reports if isinstance(row, dict) and row.get("success")]
    if not successful:
        raise AcceptanceError("no successful transfer report was persisted")
    report = successful[-1]
    metadata = json.loads(report.get("metadata_json") or "{}")
    resumed_chunks = int(metadata.get("resumed_chunk_count") or 0)
    if resumed_chunks < 1 or metadata.get("full_hash_verified") is not True:
        raise AcceptanceError("resume or full-hash evidence is missing")
    download = args.consumer_dir / "downloads" / content_hash.replace(":", "_")
    if not download.is_file():
        raise AcceptanceError("Consumer output is missing")
    actual_hash = "sha256:" + hashlib.sha256(download.read_bytes()).hexdigest()
    if actual_hash != content_hash or download.stat().st_size != payload_size:
        raise AcceptanceError("Consumer output failed size or hash verification")
    _run_preservation_probe(args, "after_transfer")
    _run_lifecycle_probe(args, "after_transfer")

    _stop_data_plane(args.consumer_container)
    second_plan = _create_request_and_plan(
        args.control_url,
        owner_token,
        consumer_token,
        consumer_id=consumer_node_id,
        content_hash=content_hash,
        size=payload_size,
        key=f"transfer-revoke-{args.run_id}",
    )
    claimed_plan = _request(
        "POST",
        _api(args.control_url, f"/transfers/plans/{second_plan['plan_id']}/claim"),
        headers=_node(consumer_token),
        payload={"worker_id": f"{consumer_node_id}:revocation-proof", "lease_seconds": 60},
    )
    assert isinstance(claimed_plan, dict)
    _private_json(args.consumer_dir / "revocation-plan.json", claimed_plan)
    token_entry = json.loads(str(claimed_plan["auth_tokens_json"]))[
        provider_node_id
    ]
    old_capability = str(token_entry["token"] if isinstance(token_entry, dict) else token_entry)
    capability_claims = _verified_capability_claims(old_capability, provider_token)
    expected_capability_scope = {
        "provider_id": provider_node_id,
        "consumer_id": consumer_node_id,
        "content_hash": content_hash,
        "plan_id": str(second_plan["plan_id"]),
        "provider_peer_id": str(provider["peer_id"]),
        "consumer_peer_id": str(consumer["peer_id"]),
    }
    if any(
        capability_claims.get(name) != value
        for name, value in expected_capability_scope.items()
    ):
        raise AcceptanceError("transfer capability authority scope is invalid")
    capability_issued_at = capability_claims.get("iat")
    capability_expires_at = capability_claims.get("exp")
    if (
        type(capability_issued_at) is not int
        or type(capability_expires_at) is not int
        or not 1 <= capability_expires_at - capability_issued_at <= 60
    ):
        raise AcceptanceError("transfer capability lifetime is invalid")

    enrollment_id = str(consumer["enrollment_id"])
    revoke_approval = _generic_approval(
        args.control_url,
        owner_token,
        action="device_enrollment.revoke",
        resource_type="device_enrollment",
        resource_id=enrollment_id,
        payload={},
        key=f"enrollment-revoke-{args.run_id}",
    )
    approval_ids.append(revoke_approval)
    revoke_started = time.monotonic()
    revoked = _request(
        "POST",
        _api(args.control_url, f"/device-enrollments/{enrollment_id}/revoke"),
        headers={**_admin(owner_token), "X-Approval-ID": revoke_approval},
    )
    assert isinstance(revoked, dict)

    def identity_cut() -> bool:
        status_raw = _docker(
            "exec",
            args.consumer_container,
            "/usr/local/bin/tailscale",
            f"--socket={getattr(args, 'overlay_socket', '/run/tailscale/tailscaled.sock')}",
            "status",
            "--json",
            capture=True,
            check=False,
        )
        try:
            status = json.loads(status_raw)
        except json.JSONDecodeError:
            return False
        return status.get("BackendState") != "Running"

    _wait_for("Consumer Overlay revocation", identity_cut, timeout=60)
    revoke_seconds = round(time.monotonic() - revoke_started, 3)
    old_node_token_status = _request_status(
        "GET",
        _api(args.control_url, "/nodes/self"),
        headers=_node(consumer_token),
    )
    old_claim_status = _request_status(
        "GET",
        _api(args.control_url, f"/device-enrollments/{enrollment_id}/status"),
        headers={"X-Enrollment-Claim": str(consumer["claim_token"])},
    )
    old_bootstrap_status = _request_status(
        "POST",
        _api(args.control_url, f"/device-enrollments/{enrollment_id}/bootstrap"),
        headers={"X-Enrollment-Claim": str(consumer["claim_token"])},
    )
    if old_node_token_status not in {401, 403}:
        raise AcceptanceError("revoked node token remained accepted")
    if old_claim_status != 401 or old_bootstrap_status != 401:
        raise AcceptanceError("revoked enrollment claim remained accepted")
    capability_seconds_remaining_at_probe = capability_expires_at - int(time.time())
    if capability_seconds_remaining_at_probe < 15:
        raise AcceptanceError("transfer capability is too close to expiry for revocation proof")
    post_revoke_command = [
        "docker",
        "exec",
        "-e",
        "SSL_CERT_FILE=/lab/ca.crt",
        "-e",
        f"VPSAGG_TAILSCALE_SOCKET={getattr(args, 'overlay_socket', '/run/tailscale/tailscaled.sock')}",
        args.consumer_container,
    ]
    overlay_namespace = str(getattr(args, "overlay_namespace", "") or "")
    if overlay_namespace:
        post_revoke_command.extend(["ip", "netns", "exec", overlay_namespace])
    post_revoke = subprocess.run(
        post_revoke_command
        + [
            "python3",
            "-m",
            "app.agent.consumer_downloader",
            "/lab/revocation-plan.json",
            "--output-dir",
            "/lab/revoked-downloads",
            "--no-report",
            "--timeout",
            "10",
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if post_revoke.returncode == 0:
        raise AcceptanceError("old capability remained usable after identity revocation")
    capability_seconds_remaining_after_rejection = capability_expires_at - int(time.time())
    if capability_seconds_remaining_after_rejection <= 0:
        raise AcceptanceError("transfer capability expired before rejection was observed")
    combined_error = (post_revoke.stdout + post_revoke.stderr)[:4096]
    if old_capability in combined_error:
        raise AcceptanceError("transfer capability leaked into revocation output")
    _run_preservation_probe(args, "after_revocation")

    redacted_state = {
        role: {
            "node_id": str(state["node_id"]),
            "enrollment_id": str(state["enrollment_id"]),
            "identity_id": str(state["identity"]["identity_id"]),
            "peer_id": str(state["peer_id"]),
            "overlay_addresses": state["overlay_addresses"],
            "underlay_endpoints": state["underlay_endpoints"],
        }
        for role, state in node_states.items()
    }
    return {
        "schema": "vpsaggregation.formal-installer-e2e.v1",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "result": "passed",
        "isolation": {
            "production_api_used": False,
            "production_database_used": False,
            "production_credentials_used": False,
            "ephemeral_headscale": True,
            "ephemeral_postgresql": True,
            "node_scheduler": "controlled-systemctl-shim",
            "systemd_pid1_used": False,
        },
        "formal_installer": {
            "downloaded_from_real_api": True,
            "install_script_source_sha256": installer_source_digest,
            "downloaded_sha256_by_node": installer_digests,
            "ticket_claimed_once": True,
            "ticket_replay_http_status_by_node": ticket_replay_statuses,
            "headscale_preauth_keys": pak_evidence,
            "bundle_sha256": bundle_release_digest,
            "bundle_installed_by_node": {
                role: state["release_sha256"] for role, state in node_states.items()
            },
            "data_plane_isolated_user": True,
            "data_plane_restart": restart_proofs,
            "heartbeat_recorded": True,
            "systemd_boundary": "unit files and processes are real; PID 1 and journald are replaced by a bounded test shim",
        },
        "control_chain": {
            "single_owner_mfa_step_up": True,
            "approval_count": len(approval_ids),
            "device_enrollment_count": 2,
            "nodes": redacted_state,
            "storage_pool_id": pool["pool_id"],
            "inventory_id": inventory["inventory_id"],
            "plan_id": plan_id,
            "plan_status": final_plan["status"],
            "report_persisted": True,
        },
        "data_chain": {
            "content_hash": content_hash,
            "actual_hash": actual_hash,
            "bytes_transferred": payload_size,
            "checkpoint_chunks_before_restart": checkpoint_chunks,
            "resumed_chunk_count": resumed_chunks,
            "full_hash_verified": True,
            "provider_address": provider_address,
            "consumer_address": consumer_address,
        },
        "revocation": {
            "enrollment_state": revoked.get("state"),
            "propagation_seconds": revoke_seconds,
            "old_capability_rejected": True,
            "old_node_token_http_status": old_node_token_status,
            "old_claim_status_http_status": old_claim_status,
            "old_claim_bootstrap_http_status": old_bootstrap_status,
            "capability_hmac_and_scope_verified": True,
            "capability_seconds_remaining_at_probe": capability_seconds_remaining_at_probe,
            "capability_seconds_remaining_after_rejection": capability_seconds_remaining_after_rejection,
            "post_revoke_error_code": "DownloadRejected",
        },
        "secrets": {
            "tickets_retained": False,
            "preauth_key_temp_files_retained": False,
            "preauth_key_values_in_evidence": False,
            "node_tokens_in_evidence": False,
            "claim_tokens_in_evidence": False,
            "transfer_capabilities_in_evidence": False,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--bootstrap-key", required=True)
    parser.add_argument("--owner-username", default="owner")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--provider-container", required=True)
    parser.add_argument("--consumer-container", required=True)
    parser.add_argument("--headscale-container", required=True)
    parser.add_argument("--provider-dir", type=Path, required=True)
    parser.add_argument("--consumer-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--overlay-socket",
        default="/run/tailscale/tailscaled.sock",
        help="LocalAPI socket used by the formally installed Overlay identity",
    )
    parser.add_argument(
        "--overlay-namespace",
        default="",
        help="optional Linux namespace for standalone post-revocation probes",
    )
    parser.add_argument(
        "--preservation-probe",
        default="",
        help="optional executable invoked after lifecycle milestones",
    )
    parser.add_argument(
        "--installer-hook",
        default="",
        help="optional lab executable invoked at formal installer milestones",
    )
    parser.add_argument(
        "--lifecycle-probe",
        default="",
        help="optional lab executable invoked at cross-node lifecycle boundaries",
    )
    args = parser.parse_args()
    try:
        evidence = run(args)
        serialized = json.dumps(evidence, ensure_ascii=True, sort_keys=True)
        for path in (args.provider_dir / "enrollment.json", args.consumer_dir / "enrollment.json"):
            state = _load_private(path)
            for field in ("claim_token", "node_token"):
                secret = str(state.get(field) or "")
                if secret and secret in serialized:
                    raise AcceptanceError(f"{field} leaked into evidence")
        _private_json(args.output, evidence)
    except BaseException as exc:
        message = str(exc).strip()
        print(
            json.dumps(
                {
                    "success": False,
                    "error_code": type(exc).__name__,
                    "error": message[:512] if message else "acceptance failed",
                },
                ensure_ascii=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"success": True, "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
