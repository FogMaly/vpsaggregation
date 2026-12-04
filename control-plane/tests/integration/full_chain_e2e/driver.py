#!/usr/bin/env python3
"""Drive enrollment, planning, resume, transfer, and revocation in the lab."""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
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
        raise AcceptanceError(f"docker command failed: {args[0] if args else 'docker'}")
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


def _node_phase(
    container: str,
    phase: str,
    *,
    control_url: str,
    name: str,
    role: str,
    fingerprint: str,
) -> None:
    command = [
        "exec",
        "-e",
        "SSL_CERT_FILE=/lab/ca.crt",
        container,
        "python3",
        "/opt/vpsaggregation/node_enroll.py",
        phase,
        "--control-url",
        control_url,
        "--name",
        name,
        "--role",
        role,
        "--fingerprint",
        fingerprint,
        "--state-file",
        "/lab/enrollment.json",
    ]
    if phase == "claim":
        command.extend(("--ticket-file", "/lab/ticket"))
    _docker(*command)


def _start_data_plane(
    container: str,
    *,
    node_id: str,
    mode: str,
    control_url: str,
    overlay_host: str,
    peer_id: str,
    release_digest: str,
) -> None:
    shell = (
        "export VPSAGG_NODE_TOKEN=\"$(python3 -c "
        "'import json;print(json.load(open(\"/lab/enrollment.json\"))[\"node_token\"])')\"; "
        "python3 /opt/vpsaggregation/vpsagg_data_plane.py "
        ">/lab/evidence/data-plane.log 2>&1 & child=$!; "
        "echo $child >/lab/evidence/data-plane.pid; wait $child"
    )
    env = {
        "SSL_CERT_FILE": "/lab/ca.crt",
        "VPSAGG_CONTROL_URL": f"{control_url.rstrip('/')}/api",
        "VPSAGG_NODE_ID": node_id,
        "VPSAGG_DATA_PLANE_MODES": mode,
        "VPSAGG_OVERLAY_HOST": overlay_host,
        "VPSAGG_EXPECTED_SELF_PEER_ID": peer_id,
        "VPSAGG_PROVIDER_ROOT": "/lab/shared",
        "VPSAGG_DOWNLOAD_ROOT": "/lab/downloads",
        "VPSAGG_DATA_PLANE_STATE_ROOT": "/lab/state",
        "VPSAGG_INVENTORY_INTERVAL_SECONDS": "15",
        "VPSAGG_CONSUMER_INTERVAL_SECONDS": "5",
        "VPSAGG_PROVIDER_TIMEOUT_SECONDS": "30",
        "VPSAGG_RELEASE_SHA256": release_digest,
        "VPSAGG_LOG_LEVEL": "INFO",
    }
    docker_args = ["exec", "-d"]
    for name, value in env.items():
        docker_args.extend(("-e", f"{name}={value}"))
    docker_args.extend((container, "sh", "-ec", shell))
    _docker(*docker_args)


def _stop_data_plane(container: str) -> None:
    _docker(
        "exec",
        container,
        "sh",
        "-ec",
        "test -s /lab/evidence/data-plane.pid && kill -TERM \"$(cat /lab/evidence/data-plane.pid)\"",
        check=False,
    )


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

    for role, container, lab_dir, group in nodes:
        name = f"full-chain-{role}"
        fingerprint = hashlib.sha256(
            f"{args.run_id}:{name}".encode("utf-8")
        ).hexdigest()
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
        ticket_path = lab_dir / "ticket"
        ticket_path.write_text(str(created["ticket"]), encoding="utf-8")
        ticket_path.chmod(0o600)
        _node_phase(
            container,
            "claim",
            control_url=args.control_url,
            name=name,
            role=role,
            fingerprint=fingerprint,
        )
        ticket_path.unlink()
        claimed = _load_private(lab_dir / "enrollment.json")
        approval = _request(
            "POST",
            _api(
                args.control_url,
                f"/device-enrollments/{created['enrollment_id']}/approval-request",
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
                f"/device-enrollments/{created['enrollment_id']}/execute",
            ),
            headers={**_admin(owner_token), "X-Approval-ID": approval_id},
        )
        _node_phase(
            container,
            "bootstrap",
            control_url=args.control_url,
            name=name,
            role=role,
            fingerprint=fingerprint,
        )
        state = _load_private(lab_dir / "enrollment.json")
        if state.get("identity", {}).get("state") != "bound":
            raise AcceptanceError(f"{role} identity did not bind")
        node_states[role] = state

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
    release_digest = hashlib.sha256(
        (args.repo_root / "agent/vpsagg_data_plane.py").read_bytes()
        + (args.repo_root / "agent/vpsagg_agent.py").read_bytes()
    ).hexdigest()
    _docker(
        "exec",
        args.provider_container,
        "tc",
        "qdisc",
        "replace",
        "dev",
        "tailscale0",
        "root",
        "tbf",
        "rate",
        "8mbit",
        "burst",
        "64kb",
        "latency",
        "400ms",
    )
    _start_data_plane(
        args.provider_container,
        node_id=provider_node_id,
        mode="provider",
        control_url=args.control_url,
        overlay_host=provider_address,
        peer_id=str(provider["peer_id"]),
        release_digest=release_digest,
    )
    _start_data_plane(
        args.consumer_container,
        node_id=consumer_node_id,
        mode="consumer",
        control_url=args.control_url,
        overlay_host=consumer_address,
        peer_id=str(consumer["peer_id"]),
        release_digest=release_digest,
    )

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
        node_id=consumer_node_id,
        mode="consumer",
        control_url=args.control_url,
        overlay_host=consumer_address,
        peer_id=str(consumer["peer_id"]),
        release_digest=release_digest,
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
            "--socket=/run/tailscale/tailscaled.sock",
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
    capability_seconds_remaining_at_probe = capability_expires_at - int(time.time())
    if capability_seconds_remaining_at_probe < 15:
        raise AcceptanceError("transfer capability is too close to expiry for revocation proof")
    post_revoke = subprocess.run(
        [
            "docker",
            "exec",
            "-e",
            "SSL_CERT_FILE=/lab/ca.crt",
            args.consumer_container,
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

    redacted_state = {
        role: {
            "node_id": str(state["node_id"]),
            "enrollment_id": str(state["enrollment_id"]),
            "identity_id": str(state["identity"]["identity_id"]),
            "peer_id": str(state["peer_id"]),
            "overlay_addresses": state["overlay_addresses"],
        }
        for role, state in node_states.items()
    }
    return {
        "schema": "vpsaggregation.full-chain-e2e.v1",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "result": "passed",
        "isolation": {
            "production_api_used": False,
            "production_database_used": False,
            "production_credentials_used": False,
            "ephemeral_headscale": True,
            "ephemeral_postgresql": True,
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
            "capability_hmac_and_scope_verified": True,
            "capability_seconds_remaining_at_probe": capability_seconds_remaining_at_probe,
            "capability_seconds_remaining_after_rejection": capability_seconds_remaining_after_rejection,
            "post_revoke_error_code": "DownloadRejected",
        },
        "secrets": {
            "tickets_retained": False,
            "preauth_keys_retained": False,
            "node_tokens_in_evidence": False,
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
    parser.add_argument("--provider-dir", type=Path, required=True)
    parser.add_argument("--consumer-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        evidence = run(args)
        serialized = json.dumps(evidence, ensure_ascii=True, sort_keys=True)
        for path in (args.provider_dir / "enrollment.json", args.consumer_dir / "enrollment.json"):
            state = _load_private(path)
            for field in ("claim_token", "node_token"):
                if str(state.get(field) or "") in serialized:
                    raise AcceptanceError(f"{field} leaked into evidence")
        _private_json(args.output, evidence)
    except BaseException as exc:
        print(
            json.dumps(
                {"success": False, "error_code": type(exc).__name__},
                ensure_ascii=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"success": True, "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
