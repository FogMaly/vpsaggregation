#!/usr/bin/env python3
"""Claim and bind one disposable device through the real enrollment API."""
from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def _private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, sort_keys=True)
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


def _private_load(path: Path) -> dict[str, Any]:
    metadata = path.stat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
        raise RuntimeError("enrollment state must be a private regular file")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("enrollment state is invalid")
    return payload


def _request(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    expected: tuple[int, ...] = (200,),
) -> dict[str, Any]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
    if status not in expected:
        raise RuntimeError(f"enrollment API returned HTTP {status}")
    result = json.loads(raw) if raw else {}
    if not isinstance(result, dict):
        raise RuntimeError("enrollment API returned an invalid response")
    return result


def _api(control_url: str, path: str) -> str:
    return f"{control_url.rstrip('/')}/api{path}"


def claim(args: argparse.Namespace) -> None:
    ticket = args.ticket_file.read_text(encoding="utf-8").strip()
    if len(ticket) < 32 or args.ticket_file.stat().st_mode & 0o077:
        raise RuntimeError("enrollment ticket is missing or not private")
    result = _request(
        "POST",
        _api(args.control_url, "/device-enrollments/claim"),
        payload={
            "ticket": ticket,
            "name": args.name,
            "device_type": "vps",
            "os_name": "Debian full-chain lab",
            "architecture": "x86_64",
            "device_fingerprint": args.fingerprint,
        },
        expected=(201,),
    )
    _private_json(args.state_file, result)


def _tailscale_status(socket_path: str) -> dict[str, Any]:
    process = subprocess.run(
        [
            "/usr/local/bin/tailscale",
            f"--socket={socket_path}",
            "status",
            "--json",
        ],
        check=True,
        capture_output=True,
    )
    result = json.loads(process.stdout)
    if not isinstance(result, dict):
        raise RuntimeError("tailscale status is invalid")
    return result


def bootstrap(args: argparse.Namespace) -> None:
    state = _private_load(args.state_file)
    enrollment_id = str(state.get("enrollment_id") or "")
    claim_token = str(state.get("claim_token") or "")
    node_token = str(state.get("node_token") or "")
    if not enrollment_id or not claim_token or not node_token:
        raise RuntimeError("claimed enrollment state is incomplete")
    claim_headers = {"X-Enrollment-Claim": claim_token}
    delivered = _request(
        "POST",
        _api(args.control_url, f"/device-enrollments/{enrollment_id}/bootstrap"),
        headers=claim_headers,
    )
    auth_key = str(delivered.get("auth_key") or "")
    login_server = str(delivered.get("login_server") or "")
    if not auth_key or not login_server.startswith("https://"):
        raise RuntimeError("bootstrap delivery is incomplete or insecure")

    descriptor, auth_key_name = tempfile.mkstemp(prefix="vpsagg-pak-", dir="/lab")
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(auth_key)
            handle.write("\n")
        descriptor = -1
        tailscale_up = [
            "/usr/local/bin/tailscale",
            f"--socket={args.socket}",
            "up",
            "--reset",
            f"--login-server={login_server}",
            f"--auth-key=file:{auth_key_name}",
            f"--hostname={args.name}",
            "--accept-dns=false",
            "--netfilter-mode=off",
            "--timeout=60s",
        ]
        if os.environ.get("VPSAGG_E2E_ENROLLMENT_SHIELDS_UP") == "true":
            tailscale_up.append("--shields-up=true")
        subprocess.run(
            tailscale_up,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(auth_key_name)
        except FileNotFoundError:
            pass

    deadline = time.monotonic() + 30
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = _tailscale_status(args.socket)
        if status.get("BackendState") == "Running" and status.get("Self", {}).get("ID"):
            break
        time.sleep(0.25)
    else:
        raise RuntimeError("tailscaled did not reach Running after enrollment")

    peer_id = str(status["Self"]["ID"])
    addresses = [str(value) for value in status["Self"].get("TailscaleIPs", [])]
    _request(
        "POST",
        _api(
            args.control_url,
            f"/device-enrollments/{enrollment_id}/bootstrap/ack",
        ),
        headers=claim_headers,
    )
    identity = _request(
        "PUT",
        _api(args.control_url, "/network/identities/self"),
        headers={"X-Node-Token": node_token},
        payload={
            "provider": "headscale",
            "provider_node_id": peer_id,
            "addresses": addresses,
            "enrollment_id": delivered["network_enrollment_id"],
            "binding_token": delivered["binding_token"],
        },
    )
    _request(
        "POST",
        _api(args.control_url, "/nodes/heartbeat"),
        headers={"X-Node-Token": node_token},
        payload={
            "rtt_ms": 1,
            "packet_loss_pct": 0,
            "cpu_usage_pct": 10,
            "memory_usage_pct": 20,
            "free_bandwidth_mbps": 1000,
            "ip_address": next(
                value for value in addresses if value.startswith("100.")
            ),
            "region": "LAB",
            "roles": args.role,
            "capabilities": "http_range",
        },
    )
    result = {
        **state,
        "claim_token": claim_token,
        "node_token": node_token,
        "identity": identity,
        "peer_id": peer_id,
        "overlay_addresses": addresses,
        "login_server": login_server,
        "connected": True,
    }
    _private_json(args.state_file, result)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("claim", "bootstrap"))
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--role", choices=("provider", "consumer"), required=True)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--ticket-file", type=Path)
    parser.add_argument("--state-file", type=Path, required=True)
    parser.add_argument("--socket", default="/run/tailscale/tailscaled.sock")
    args = parser.parse_args()
    if args.phase == "claim":
        if args.ticket_file is None:
            parser.error("claim requires --ticket-file")
        claim(args)
    else:
        bootstrap(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
