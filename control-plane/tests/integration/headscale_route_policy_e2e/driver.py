#!/usr/bin/env python3
"""Prove route and ACL control against real Headscale and tailscaled nodes."""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request


class AcceptanceError(RuntimeError):
    pass


def _totp_code(secret: str) -> str:
    normalized = "".join(secret.strip().upper().split())
    padding = "=" * ((8 - len(normalized) % 8) % 8)
    key = base64.b32decode(normalized + padding, casefold=True)
    counter = int(time.time()) // 30
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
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
        raise AcceptanceError(
            f"{method} request failed: {type(exc.reason).__name__}"
        ) from None
    if status not in expected:
        safe_path = urllib.parse.urlsplit(url).path
        detail = ""
        try:
            error_payload = json.loads(raw) if raw else {}
            if isinstance(error_payload, dict) and isinstance(
                error_payload.get("detail"), str
            ):
                detail = f": {error_payload['detail'][:240]}"
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        raise AcceptanceError(
            f"{method} {safe_path} returned HTTP {status}{detail}"
        )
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
    interval: float = 0.4,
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
        ["docker", *args], check=False, text=True, capture_output=capture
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
    token = str(session.get("access_token") or "") if isinstance(session, dict) else ""
    observed = _request(
        "GET", _api(control_url, "/auth/session"), headers=_admin(token)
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
    return token


def _approval(
    control_url: str,
    token: str,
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
        headers=_admin(token),
        payload={
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "payload": payload,
            "reason": "Isolated Headscale route and policy acceptance operation",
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


def _node_phase(
    container: str,
    phase: str,
    *,
    control_url: str,
    name: str,
    role: str,
    fingerprint: str,
    enrollment_shields_up: bool = False,
) -> None:
    command = [
        "exec",
        "-e",
        "SSL_CERT_FILE=/lab/ca.crt",
    ]
    if phase == "bootstrap" and enrollment_shields_up:
        command.extend(("-e", "VPSAGG_E2E_ENROLLMENT_SHIELDS_UP=true"))
    command.extend(
        [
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
    )
    if phase == "claim":
        command.extend(("--ticket-file", "/lab/ticket"))
    _docker(*command)


def _enroll(
    *,
    control_url: str,
    owner_token: str,
    run_id: str,
    container: str,
    lab_dir: Path,
    name: str,
    role: str,
    group: str,
    accept_site_routes: bool = False,
    site_id: str | None = None,
    routes: list[str] | None = None,
    enrollment_shields_up: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    fingerprint = hashlib.sha256(f"{run_id}:{name}".encode()).hexdigest()
    enrollment_payload = {
        "name": name,
        "device_type": "vps",
        "requested_group": group,
        "ephemeral": False,
        "accept_site_routes": accept_site_routes,
        "site_id": site_id,
        "advertise_routes": routes or [],
    }
    approval_ids: list[str] = []
    create_approval = _approval(
        control_url,
        owner_token,
        action="device_enrollment.create",
        resource_type="device_enrollment_request",
        resource_id=name,
        payload=enrollment_payload,
        key=f"route-policy-create-{run_id}-{name}",
    )
    approval_ids.append(create_approval)
    created = _request(
        "POST",
        _api(control_url, "/device-enrollments"),
        headers={**_admin(owner_token), "X-Approval-ID": create_approval},
        payload=enrollment_payload,
        expected=(201,),
    )
    assert isinstance(created, dict)
    ticket_path = lab_dir / "ticket"
    ticket_path.write_text(str(created["ticket"]), encoding="utf-8")
    ticket_path.chmod(0o600)
    try:
        _node_phase(
            container,
            "claim",
            control_url=control_url,
            name=name,
            role=role,
            fingerprint=fingerprint,
        )
    finally:
        ticket_path.unlink(missing_ok=True)
    request = _request(
        "POST",
        _api(
            control_url,
            f"/device-enrollments/{created['enrollment_id']}/approval-request",
        ),
        headers=_admin(owner_token),
        payload={
            "reason": "Approve isolated route and policy node",
            "idempotency_key": f"route-policy-enroll-{run_id}-{name}",
            "expires_in_seconds": 900,
        },
        expected=(202,),
    )
    assert isinstance(request, dict)
    approval_ids.append(str(request["approval_id"]))
    _request(
        "POST",
        _api(
            control_url,
            f"/device-enrollments/{created['enrollment_id']}/execute",
        ),
        headers={
            **_admin(owner_token),
            "X-Approval-ID": str(request["approval_id"]),
        },
    )
    _node_phase(
        container,
        "bootstrap",
        control_url=control_url,
        name=name,
        role=role,
        fingerprint=fingerprint,
        enrollment_shields_up=enrollment_shields_up,
    )
    state = _load_private(lab_dir / "enrollment.json")
    if state.get("identity", {}).get("state") != "bound":
        raise AcceptanceError(f"{name} identity did not bind")
    return state, approval_ids


def _verify_connected_checkpoint(
    control_url: str,
    *,
    node_token: str,
    enrollment_id: str,
    node_id: str,
    identity_id: str,
    provider_node_id: str,
    requested_group: str,
) -> None:
    enrollment = _request(
        "GET",
        _api(control_url, "/device-enrollments/self"),
        headers=_node(node_token),
    )
    identity = _request(
        "GET",
        _api(control_url, "/network/identities/self"),
        headers=_node(node_token),
    )
    if not isinstance(enrollment, dict) or not isinstance(identity, dict) or not all(
        (
            enrollment.get("enrollment_id") == enrollment_id,
            enrollment.get("node_id") == node_id,
            enrollment.get("requested_group") == requested_group,
            enrollment.get("state") == "connected",
            enrollment.get("identity_id") == identity_id,
            enrollment.get("provider_node_id") == provider_node_id,
            identity.get("identity_id") == identity_id,
            identity.get("node_id") == node_id,
            identity.get("provider") == "headscale",
            identity.get("provider_node_id") == provider_node_id,
            identity.get("state") == "bound",
            identity.get("revoked_at") is None,
        )
    ):
        raise AcceptanceError("connected identity authority read-back did not match")


def _policy_document(*, allow: bool, route_prefix: str) -> dict[str, Any]:
    rules: list[dict[str, Any]] = [
        {
            "subjects": ["tag:site-gateway"],
            "destinations": ["tag:site-gateway"],
            "ports": ["icmp:*"],
            "via": [],
        }
    ]
    if allow:
        rules.extend(
            (
                {
                    "subjects": ["tag:compute"],
                    "destinations": ["tag:site-gateway"],
                    "ports": ["tcp:18443"],
                    "via": [],
                },
                {
                    "subjects": ["tag:compute"],
                    "destinations": [route_prefix],
                    "ports": ["tcp:19443"],
                    "via": [],
                },
            )
        )
    return {
        "name": "Headscale route policy acceptance",
        "groups": {"group:tag-admins": ["tag-admin@"]},
        "tag_owners": {
            "tag:quarantine": ["group:tag-admins"],
            "tag:compute": ["group:tag-admins"],
            "tag:site-gateway": ["group:tag-admins"],
        },
        "rules": rules,
        "notes": "deny" if not allow else "allow exact route acceptance ports",
    }


def _create_policy(
    control_url: str,
    owner_token: str,
    *,
    allow: bool,
    route_prefix: str,
) -> dict[str, Any]:
    result = _request(
        "POST",
        _api(control_url, "/network/policies/candidates"),
        headers=_admin(owner_token),
        payload=_policy_document(allow=allow, route_prefix=route_prefix),
        expected=(201,),
    )
    assert isinstance(result, dict)
    preview = _request(
        "GET",
        _api(control_url, f"/network/policies/{result['policy_id']}/preview"),
        headers=_admin(owner_token),
    )
    if not isinstance(preview, dict) or not all(
        (
            preview.get("validation_status") == "valid",
            preview.get("publish_ready") is True,
            preview.get("publish_mode") == "database",
            preview.get("provider") == "headscale",
        )
    ):
        raise AcceptanceError("Headscale rejected the compiled policy preview")
    result["preview"] = {
        "validation_status": preview["validation_status"],
        "publish_ready": preview["publish_ready"],
        "active_revision": preview.get("active_revision"),
    }
    return result


def _activate_policy(
    control_url: str,
    owner_token: str,
    *,
    policy_id: str,
    expected_revision: str | None,
    run_id: str,
    phase: str,
) -> tuple[dict[str, Any], str]:
    payload = {
        "expected_active_revision": expected_revision,
        "idempotency_key": f"route-policy-{phase}-{run_id}",
    }
    approval_payload = {
        key: value for key, value in payload.items() if value is not None
    }
    approval_id = _approval(
        control_url,
        owner_token,
        action="policy.activate",
        resource_type="network_policy",
        resource_id=policy_id,
        payload=approval_payload,
        key=f"route-policy-approval-{phase}-{run_id}",
    )
    result = _request(
        "POST",
        _api(control_url, f"/network/policies/{policy_id}/activate"),
        headers={**_admin(owner_token), "X-Approval-ID": approval_id},
        payload=payload,
    )
    assert isinstance(result, dict)
    if result.get("state") != "active":
        raise AcceptanceError("policy activation did not reach active")
    return result, approval_id


def _rollback_policy(
    control_url: str,
    owner_token: str,
    *,
    policy_id: str,
    expected_revision: str,
    run_id: str,
) -> tuple[dict[str, Any], str]:
    payload = {
        "expected_active_revision": expected_revision,
        "idempotency_key": f"route-policy-rollback-deny-{run_id}",
    }
    approval_id = _approval(
        control_url,
        owner_token,
        action="policy.rollback",
        resource_type="network_policy",
        resource_id=policy_id,
        payload=payload,
        key=f"route-policy-rollback-approval-{run_id}",
    )
    result = _request(
        "POST",
        _api(control_url, f"/network/policies/{policy_id}/rollback"),
        headers={**_admin(owner_token), "X-Approval-ID": approval_id},
        payload=payload,
    )
    assert isinstance(result, dict)
    if result.get("state") != "active":
        raise AcceptanceError("policy rollback did not restore deny policy")
    return result, approval_id


def _headscale_nodes(container: str) -> list[dict[str, Any]]:
    raw = _docker(
        "exec", container, "headscale", "nodes", "list", "-o", "json", capture=True
    )
    result = json.loads(raw)
    if not isinstance(result, list):
        raise AcceptanceError("Headscale node inventory is invalid")
    return [item for item in result if isinstance(item, dict)]


def _node_by_id(nodes: list[dict[str, Any]], node_id: str) -> dict[str, Any]:
    for item in nodes:
        if str(item.get("id") or item.get("ID") or "") == node_id:
            return item
    raise AcceptanceError(f"Headscale node {node_id} was not found")


def _route_values(node: dict[str, Any], key: str) -> list[str]:
    camel = "".join(
        part if index == 0 else part.title()
        for index, part in enumerate(key.split("_"))
    )
    value = node.get(key, node.get(camel, []))
    return sorted(item for item in value if isinstance(item, str)) if isinstance(value, list) else []


def _sanitized_node(node: dict[str, Any]) -> dict[str, Any]:
    user = node.get("user") if isinstance(node.get("user"), dict) else {}
    return {
        "id": str(node.get("id") or node.get("ID") or ""),
        "name": str(node.get("name") or ""),
        "user": str(user.get("name") or ""),
        "ip_addresses": [
            item for item in node.get("ip_addresses", []) if isinstance(item, str)
        ],
        "tags": [item for item in node.get("tags", []) if isinstance(item, str)],
        "available_routes": _route_values(node, "available_routes"),
        "approved_routes": _route_values(node, "approved_routes"),
        "online": bool(node.get("online")),
    }


def _policy_readback(container: str) -> dict[str, Any]:
    raw = _docker(
        "exec",
        container,
        "headscale",
        "policy",
        "get",
        "-o",
        "json",
        capture=True,
    )
    result = json.loads(raw)
    if isinstance(result, dict) and isinstance(result.get("policy"), str):
        result = json.loads(result["policy"])
    if not isinstance(result, dict):
        raise AcceptanceError("Headscale policy read-back is invalid")
    return result


def _set_tailscale(container: str, *settings: str) -> None:
    _docker(
        "exec",
        container,
        "tailscale",
        "--socket=/run/tailscale/tailscaled.sock",
        "set",
        *settings,
    )


def _tailscale_prefs(container: str) -> dict[str, Any]:
    raw = _docker(
        "exec",
        container,
        "tailscale",
        "--socket=/run/tailscale/tailscaled.sock",
        "debug",
        "prefs",
        capture=True,
    )
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise AcceptanceError("tailscaled preferences are invalid")
    return result


def _shields_up(container: str) -> bool:
    return _tailscale_prefs(container).get("ShieldsUp") is True


def _peer_visible(container: str, peer_id: str) -> bool:
    raw = _docker(
        "exec",
        container,
        "tailscale",
        "--socket=/run/tailscale/tailscaled.sock",
        "status",
        "--json",
        capture=True,
    )
    status = json.loads(raw)
    peers = status.get("Peer") if isinstance(status, dict) else None
    if peers is None:
        return False
    if not isinstance(peers, dict):
        raise AcceptanceError("tailscaled peer inventory is invalid")
    return any(
        isinstance(value, dict) and str(value.get("ID") or "") == peer_id
        for value in peers.values()
    )


def _observe_deny_netmap_during_settlement(
    container: str,
    peer_id: str,
    *,
    minimum_seconds: float = 10.0,
) -> float:
    started = time.monotonic()
    _docker(
        "exec",
        container,
        "tailscale",
        "--socket=/run/tailscale/tailscaled.sock",
        "debug",
        "force-netmap-update",
    )
    absent_since: float | None = None
    converged_at: float | None = None
    deadline = started + minimum_seconds
    while time.monotonic() < deadline:
        now = time.monotonic()
        if _peer_visible(container, peer_id):
            absent_since = None
            converged_at = None
        else:
            absent_since = absent_since or now
            if now - absent_since >= 1.5 and converged_at is None:
                converged_at = now
        time.sleep(0.2)
    if converged_at is None:
        raise AcceptanceError("initial deny netmap did not converge during settlement")
    return converged_at - started


def _curl(
    container: str,
    *,
    hostname: str,
    address: str,
    port: int,
    output: str,
    timeout: int = 5,
) -> tuple[bool, float]:
    started = time.monotonic()
    process = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "curl",
            "--silent",
            "--show-error",
            "--fail",
            "--cacert",
            "/lab/ca.crt",
            "--resolve",
            f"{hostname}:{port}:{address}",
            "--connect-timeout",
            "2",
            "--max-time",
            str(timeout),
            f"https://{hostname}:{port}/payload.bin",
            "--output",
            output,
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return process.returncode == 0, time.monotonic() - started


def _stable_failure(
    container: str,
    *,
    hostname: str,
    address: str,
    port: int,
) -> float:
    total = 0.0
    for _ in range(2):
        succeeded, elapsed = _curl(
            container,
            hostname=hostname,
            address=address,
            port=port,
            output="/dev/null",
        )
        total += elapsed
        if succeeded:
            raise AcceptanceError(f"deny was bypassed for {hostname}:{port}")
        time.sleep(0.5)
    return total


def _wait_download(
    description: str,
    container: str,
    *,
    hostname: str,
    address: str,
    port: int,
    output: str,
) -> float:
    started = time.monotonic()

    def attempt() -> bool:
        succeeded, _elapsed = _curl(
            container,
            hostname=hostname,
            address=address,
            port=port,
            output=output,
            timeout=10,
        )
        return succeeded

    _wait_for(description, attempt, timeout=60, interval=0.5)
    return time.monotonic() - started


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _route_state(
    control_url: str,
    owner_token: str,
    *,
    route_id: str,
    state: str,
    run_id: str,
    phase: str,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    payload = {
        "state": state,
        "idempotency_key": f"route-{phase}-{run_id}",
    }
    approval_id = _approval(
        control_url,
        owner_token,
        action="route.state.change",
        resource_type="network_route",
        resource_id=route_id,
        payload=payload,
        key=f"route-state-approval-{phase}-{run_id}",
    )
    route = _request(
        "POST",
        _api(control_url, f"/network/routes/{route_id}/state"),
        headers={**_admin(owner_token), "X-Approval-ID": approval_id},
        payload=payload,
    )
    assert isinstance(route, dict)
    mutations = _request(
        "GET",
        _api(
            control_url,
            "/network/route-mutations?"
            + urllib.parse.urlencode({"route_id": route_id, "limit": 100}),
        ),
        headers=_admin(owner_token),
    )
    if not isinstance(mutations, list):
        raise AcceptanceError("route mutation history is invalid")
    mutation = next(
        (
            item
            for item in reversed(mutations)
            if isinstance(item, dict) and item.get("target_state") == state
        ),
        None,
    )
    if not isinstance(mutation, dict) or not all(
        (
            mutation.get("status") == "completed",
            mutation.get("provider") == "headscale",
            mutation.get("provider_revision"),
            mutation.get("error_code") is None,
        )
    ):
        raise AcceptanceError("route mutation did not complete with provider read-back")
    return route, approval_id, mutation


def run(args: argparse.Namespace) -> dict[str, Any]:
    started_at = dt.datetime.now(dt.timezone.utc)
    route_prefix = args.route_prefix
    owner_token = _initialize_owner(
        args.control_url, args.bootstrap_key, args.owner_username
    )
    approval_ids: list[str] = []

    deny_candidate = _create_policy(
        args.control_url,
        owner_token,
        allow=False,
        route_prefix=route_prefix,
    )
    deny_active, approval_id = _activate_policy(
        args.control_url,
        owner_token,
        policy_id=str(deny_candidate["policy_id"]),
        expected_revision=None,
        run_id=args.run_id,
        phase="initial-deny",
    )
    approval_ids.append(approval_id)

    client, client_approvals = _enroll(
        control_url=args.control_url,
        owner_token=owner_token,
        run_id=args.run_id,
        container=args.client_container,
        lab_dir=args.client_dir,
        name="route-policy-client",
        role="consumer",
        group="compute",
        accept_site_routes=True,
        enrollment_shields_up=True,
    )
    if not _shields_up(args.client_container):
        raise AcceptanceError("client enrollment did not fail closed with shields up")
    _set_tailscale(args.client_container, "--shields-up=false")
    gateway, gateway_approvals = _enroll(
        control_url=args.control_url,
        owner_token=owner_token,
        run_id=args.run_id,
        container=args.gateway_container,
        lab_dir=args.gateway_dir,
        name="route-policy-gateway",
        role="provider",
        group="site-gateway",
        site_id=args.site_id,
        routes=[route_prefix],
        enrollment_shields_up=True,
    )
    approval_ids.extend(client_approvals + gateway_approvals)

    client_token = str(client["node_token"])
    gateway_token = str(gateway["node_token"])
    gateway_node_id = str(gateway["node_id"])
    gateway_peer_id = str(gateway["peer_id"])
    gateway_overlay_ip = next(
        item for item in gateway["overlay_addresses"] if item.startswith("100.")
    )
    if gateway.get("connected") is not True or not _shields_up(args.gateway_container):
        raise AcceptanceError(
            "gateway was not connected while its enrollment shield remained active"
        )
    settlement_started = time.monotonic()
    _verify_connected_checkpoint(
        args.control_url,
        node_token=gateway_token,
        enrollment_id=str(gateway["enrollment_id"]),
        node_id=gateway_node_id,
        identity_id=str(gateway["identity"]["identity_id"]),
        provider_node_id=gateway_peer_id,
        requested_group="site-gateway",
    )
    initial_deny_netmap_convergence_seconds = _observe_deny_netmap_during_settlement(
        args.client_container, gateway_peer_id
    )
    _verify_connected_checkpoint(
        args.control_url,
        node_token=gateway_token,
        enrollment_id=str(gateway["enrollment_id"]),
        node_id=gateway_node_id,
        identity_id=str(gateway["identity"]["identity_id"]),
        provider_node_id=gateway_peer_id,
        requested_group="site-gateway",
    )
    connected_identity_settlement_seconds = time.monotonic() - settlement_started
    _set_tailscale(args.gateway_container, "--shields-up=false")
    if _shields_up(args.gateway_container):
        raise AcceptanceError("gateway enrollment shield did not release after binding")

    _set_tailscale(args.client_container, "--accept-routes=true")
    _set_tailscale(
        args.gateway_container,
        f"--advertise-routes={route_prefix}",
        "--netfilter-mode=on",
        "--snat-subnet-routes=true",
        "--stateful-filtering=true",
    )

    advertise_started = time.monotonic()

    def route_is_available() -> bool:
        node = _node_by_id(_headscale_nodes(args.headscale_container), gateway_peer_id)
        return route_prefix in _route_values(node, "available_routes")

    _wait_for("Headscale advertised route", route_is_available, timeout=60)
    advertise_seconds = time.monotonic() - advertise_started

    route_payload = {
        "prefix": route_prefix,
        "site_id": args.site_id,
        "advertiser_node_id": gateway_node_id,
        "priority": 100,
        "is_exit_route": False,
        "metadata": {},
    }
    route = _request(
        "POST",
        _api(args.control_url, "/network/routes"),
        headers=_node(gateway_token),
        payload=route_payload,
        expected=(201,),
    )
    assert isinstance(route, dict)
    route_id = str(route["route_id"])

    approve_started = time.monotonic()
    approved, approval_id, approve_mutation = _route_state(
        args.control_url,
        owner_token,
        route_id=route_id,
        state="approved",
        run_id=args.run_id,
        phase="approve-1",
    )
    approval_ids.append(approval_id)

    def route_is_approved() -> bool:
        node = _node_by_id(_headscale_nodes(args.headscale_container), gateway_peer_id)
        return route_prefix in _route_values(node, "approved_routes")

    _wait_for("Headscale approved route read-back", route_is_approved, timeout=30)
    approve_seconds = time.monotonic() - approve_started

    # Route exists, but the deny policy must still block both direct Overlay IP
    # access and the advertised subnet.
    deny_direct_seconds = _stable_failure(
        args.client_container,
        hostname="gateway.route.invalid",
        address=gateway_overlay_ip,
        port=18443,
    )
    deny_subnet_seconds = _stable_failure(
        args.client_container,
        hostname="target.site.invalid",
        address=args.target_ip,
        port=19443,
    )

    allow_candidate = _create_policy(
        args.control_url,
        owner_token,
        allow=True,
        route_prefix=route_prefix,
    )
    allow_started = time.monotonic()
    allow_active, approval_id = _activate_policy(
        args.control_url,
        owner_token,
        policy_id=str(allow_candidate["policy_id"]),
        expected_revision=str(deny_active["revision"]),
        run_id=args.run_id,
        phase="allow",
    )
    approval_ids.append(approval_id)
    direct_download_seconds = _wait_download(
        "direct Overlay IP allow propagation",
        args.client_container,
        hostname="gateway.route.invalid",
        address=gateway_overlay_ip,
        port=18443,
        output="/lab/downloads/gateway-payload.bin",
    )
    subnet_download_seconds = _wait_download(
        "subnet route allow propagation",
        args.client_container,
        hostname="target.site.invalid",
        address=args.target_ip,
        port=19443,
        output="/lab/downloads/site-payload.bin",
    )
    allow_seconds = time.monotonic() - allow_started

    gateway_source_hash = _sha256(args.gateway_payload)
    gateway_received_hash = _sha256(args.client_dir / "downloads/gateway-payload.bin")
    site_source_hash = _sha256(args.site_payload)
    site_received_hash = _sha256(args.client_dir / "downloads/site-payload.bin")
    if gateway_source_hash != gateway_received_hash:
        raise AcceptanceError("direct Overlay payload hash mismatch")
    if site_source_hash != site_received_hash:
        raise AcceptanceError("subnet payload hash mismatch")

    # Route withdrawal must remove only subnet reachability.  The direct
    # Overlay service remains allowed, proving this is a route enforcement
    # result rather than a coincidental ACL failure.
    withdraw_started = time.monotonic()
    withdrawn, approval_id, withdraw_mutation = _route_state(
        args.control_url,
        owner_token,
        route_id=route_id,
        state="withdrawn",
        run_id=args.run_id,
        phase="withdraw-1",
    )
    approval_ids.append(approval_id)

    def route_is_withdrawn() -> bool:
        node = _node_by_id(_headscale_nodes(args.headscale_container), gateway_peer_id)
        return route_prefix not in _route_values(node, "approved_routes")

    _wait_for("Headscale route withdrawal read-back", route_is_withdrawn, timeout=30)
    withdraw_seconds = time.monotonic() - withdraw_started
    _stable_failure(
        args.client_container,
        hostname="target.site.invalid",
        address=args.target_ip,
        port=19443,
    )
    direct_still_allowed, _ = _curl(
        args.client_container,
        hostname="gateway.route.invalid",
        address=gateway_overlay_ip,
        port=18443,
        output="/dev/null",
        timeout=10,
    )
    if not direct_still_allowed:
        raise AcceptanceError("route withdrawal unexpectedly removed direct Overlay access")

    reapprove_started = time.monotonic()
    reapproved, approval_id, reapprove_mutation = _route_state(
        args.control_url,
        owner_token,
        route_id=route_id,
        state="approved",
        run_id=args.run_id,
        phase="approve-2",
    )
    approval_ids.append(approval_id)
    _wait_for("Headscale route reapproval read-back", route_is_approved, timeout=30)
    _wait_download(
        "subnet route restoration",
        args.client_container,
        hostname="target.site.invalid",
        address=args.target_ip,
        port=19443,
        output="/lab/downloads/site-payload-restored.bin",
    )
    reapprove_seconds = time.monotonic() - reapprove_started
    if _sha256(args.client_dir / "downloads/site-payload-restored.bin") != site_source_hash:
        raise AcceptanceError("restored subnet payload hash mismatch")

    # Simulate an out-of-band Headscale administrator removing a completed
    # route. The background authority scanner must discover and repair it
    # through a new durable mutation within the two-minute SLO.
    drift_started = time.monotonic()
    _docker(
        "exec",
        args.headscale_container,
        "headscale",
        "nodes",
        "approve-routes",
        "--identifier",
        gateway_peer_id,
        "--routes",
        "",
    )
    _wait_for("manual Headscale route drift", route_is_withdrawn, timeout=20)
    _wait_for("automatic route drift repair", route_is_approved, timeout=120)
    drift_repair: dict[str, Any] | None = None

    def durable_drift_repair() -> bool:
        nonlocal drift_repair
        drift_mutations = _request(
            "GET",
            _api(
                args.control_url,
                "/network/route-mutations?"
                + urllib.parse.urlencode({"route_id": route_id, "limit": 100}),
            ),
            headers=_admin(owner_token),
        )
        drift_repair = next(
            (
                item
                for item in drift_mutations
                if isinstance(item, dict)
                and item.get("actor") == "system:route-authority-reconciler"
                and item.get("status") == "completed"
                and item.get("provider_revision")
            ),
            None,
        ) if isinstance(drift_mutations, list) else None
        return drift_repair is not None

    _wait_for("durable automatic drift repair", durable_drift_repair, timeout=30)
    assert isinstance(drift_repair, dict)
    drift_repair_seconds = time.monotonic() - drift_started
    _wait_download(
        "subnet access after automatic drift repair",
        args.client_container,
        hostname="target.site.invalid",
        address=args.target_ip,
        port=19443,
        output="/lab/downloads/site-payload-after-drift.bin",
    )
    if _sha256(args.client_dir / "downloads/site-payload-after-drift.bin") != site_source_hash:
        raise AcceptanceError("drift-repaired subnet payload hash mismatch")

    deny_rollback_started = time.monotonic()
    deny_restored, approval_id = _rollback_policy(
        args.control_url,
        owner_token,
        policy_id=str(deny_candidate["policy_id"]),
        expected_revision=str(allow_active["revision"]),
        run_id=args.run_id,
    )
    approval_ids.append(approval_id)
    direct_deny_after_rollback = _stable_failure(
        args.client_container,
        hostname="gateway.route.invalid",
        address=gateway_overlay_ip,
        port=18443,
    )
    subnet_deny_after_rollback = _stable_failure(
        args.client_container,
        hostname="target.site.invalid",
        address=args.target_ip,
        port=19443,
    )
    deny_rollback_seconds = time.monotonic() - deny_rollback_started

    final_withdrawn, approval_id, final_withdraw_mutation = _route_state(
        args.control_url,
        owner_token,
        route_id=route_id,
        state="withdrawn",
        run_id=args.run_id,
        phase="withdraw-final",
    )
    approval_ids.append(approval_id)
    _wait_for("final Headscale route withdrawal", route_is_withdrawn, timeout=30)

    provider_nodes = _headscale_nodes(args.headscale_container)
    gateway_provider_state = _sanitized_node(
        _node_by_id(provider_nodes, gateway_peer_id)
    )
    if route_prefix in gateway_provider_state["approved_routes"]:
        raise AcceptanceError("final Headscale route state is still approved")
    provider_policy = _policy_readback(args.headscale_container)
    if provider_policy != deny_restored["compiled"]:
        raise AcceptanceError("final Headscale policy differs from restored deny policy")

    deployments = _request(
        "GET",
        _api(args.control_url, "/network/policies/deployments?limit=100"),
        headers=_admin(owner_token),
    )
    route_mutations = _request(
        "GET",
        _api(
            args.control_url,
            "/network/route-mutations?"
            + urllib.parse.urlencode({"route_id": route_id, "limit": 100}),
        ),
        headers=_admin(owner_token),
    )
    integrity = _request(
        "GET",
        _api(args.control_url, "/security/audit/integrity"),
        headers=_admin(owner_token),
    )
    if not isinstance(deployments, list) or any(
        not isinstance(item, dict) or item.get("status") != "completed"
        for item in deployments
    ):
        raise AcceptanceError("not every policy deployment completed")
    if not isinstance(route_mutations, list) or any(
        not isinstance(item, dict) or item.get("status") != "completed"
        for item in route_mutations
    ):
        raise AcceptanceError("not every route mutation completed")

    finished_at = dt.datetime.now(dt.timezone.utc)
    return {
        "schema": "vpsaggregation.headscale-route-policy-e2e/v1",
        "result": "pass",
        "run_id": args.run_id,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_seconds": (finished_at - started_at).total_seconds(),
        "owner_control": {
            "local_account": True,
            "totp_mfa": True,
            "step_up": True,
            "approval_mode": "single_owner",
            "approval_count": len(approval_ids),
        },
        "nodes": {
            "client": {
                "node_id": str(client["node_id"]),
                "identity_id": str(client["identity"]["identity_id"]),
                "provider_node_id": str(client["peer_id"]),
                "overlay_addresses": client["overlay_addresses"],
                "group": "compute",
            },
            "gateway": {
                "node_id": gateway_node_id,
                "identity_id": str(gateway["identity"]["identity_id"]),
                "provider_node_id": gateway_peer_id,
                "overlay_addresses": gateway["overlay_addresses"],
                "group": "site-gateway",
                "site_id": args.site_id,
            },
        },
        "route_control": {
            "route_id": route_id,
            "prefix": route_prefix,
            "advertise_seconds": advertise_seconds,
            "approve_seconds": approve_seconds,
            "withdraw_seconds": withdraw_seconds,
            "reapprove_seconds": reapprove_seconds,
            "drift_repair_seconds": drift_repair_seconds,
            "drift_repair_mutation_id": drift_repair["mutation_id"],
            "drift_repair_actor": drift_repair["actor"],
            "initial_approved_state": approved["state"],
            "withdrawn_state": withdrawn["state"],
            "reapproved_state": reapproved["state"],
            "final_state": final_withdrawn["state"],
            "mutations": route_mutations,
            "provider_final": gateway_provider_state,
            "provider_readback_revisions": [
                approve_mutation["provider_revision"],
                withdraw_mutation["provider_revision"],
                reapprove_mutation["provider_revision"],
                final_withdraw_mutation["provider_revision"],
            ],
        },
        "policy_control": {
            "sequence": ["deny", "allow", "deny"],
            "initial_deny_policy_id": deny_candidate["policy_id"],
            "allow_policy_id": allow_candidate["policy_id"],
            "final_active_policy_id": deny_restored["policy_id"],
            "allow_propagation_seconds": allow_seconds,
            "deny_rollback_seconds": deny_rollback_seconds,
            "provider_final_policy": provider_policy,
            "deployments": deployments,
        },
        "enforcement": {
            "client_shielded_during_enrollment": True,
            "gateway_shielded_until_connected_identity": True,
            "gateway_shield_released_after_connected_identity": True,
            "initial_deny_netmap_convergence_seconds": (
                initial_deny_netmap_convergence_seconds
            ),
            "connected_identity_settlement_seconds": (
                connected_identity_settlement_seconds
            ),
            "connected_identity_authority_readbacks": 2,
            "approved_route_blocked_by_initial_deny": True,
            "direct_overlay_ip_blocked_by_initial_deny": True,
            "direct_deny_probe_seconds": deny_direct_seconds,
            "subnet_deny_probe_seconds": deny_subnet_seconds,
            "allow_direct_download_seconds": direct_download_seconds,
            "allow_subnet_download_seconds": subnet_download_seconds,
            "withdraw_blocks_subnet_while_direct_remains_allowed": True,
            "reapprove_restores_subnet": True,
            "out_of_band_drift_repaired_within_120_seconds": (
                drift_repair_seconds <= 120
            ),
            "direct_overlay_ip_blocked_after_rollback": True,
            "subnet_blocked_after_rollback": True,
            "rollback_direct_deny_probe_seconds": direct_deny_after_rollback,
            "rollback_subnet_deny_probe_seconds": subnet_deny_after_rollback,
        },
        "data_exchange": {
            "direct_overlay": {
                "bytes": args.gateway_payload.stat().st_size,
                "source_sha256": gateway_source_hash,
                "received_sha256": gateway_received_hash,
                "application_transport": "tls-1.2-or-newer",
                "overlay_transport": "wireguard",
            },
            "subnet_route": {
                "bytes": args.site_payload.stat().st_size,
                "source_sha256": site_source_hash,
                "received_sha256": site_received_hash,
                "restored_received_sha256": _sha256(
                    args.client_dir / "downloads/site-payload-restored.bin"
                ),
                "application_transport": "tls-1.2-or-newer",
                "overlay_transport": "wireguard-to-site-gateway",
            },
        },
        "audit_integrity": integrity,
        "isolation": {
            "ephemeral_headscale": True,
            "ephemeral_postgresql": True,
            "ephemeral_redis": True,
            "production_cloudflare_used": False,
            "production_headscale_used": False,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--bootstrap-key", required=True)
    parser.add_argument("--owner-username", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--client-container", required=True)
    parser.add_argument("--gateway-container", required=True)
    parser.add_argument("--headscale-container", required=True)
    parser.add_argument("--client-dir", type=Path, required=True)
    parser.add_argument("--gateway-dir", type=Path, required=True)
    parser.add_argument("--gateway-payload", type=Path, required=True)
    parser.add_argument("--site-payload", type=Path, required=True)
    parser.add_argument("--site-id", required=True)
    parser.add_argument("--route-prefix", required=True)
    parser.add_argument("--target-ip", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run(args)
        _private_json(args.output, result)
    except (AcceptanceError, KeyError, StopIteration, ValueError) as exc:
        print(f"route_policy_e2e_failed: {exc}", file=os.sys.stderr)
        return 1
    print(f"route_policy_e2e_passed output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
