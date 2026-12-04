#!/usr/bin/env python3
"""Verify the live multi-provider transfer path against a disposable API.

The script deliberately accepts loopback control planes only and requires an
empty node registry. It creates disposable API state plus temporary Provider
and Consumer processes, then removes every local process and file in a finally
block. The backing disposable database remains the caller's responsibility.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONTROL_PLANE_ROOT))

from app.core.admin_mfa import totp_code


MIB = 1024 * 1024
FILE_SIZE = 512 * MIB
CHUNK_SIZE = 16 * MIB
CHUNK_COUNT = FILE_SIZE // CHUNK_SIZE
PROVIDER_PORTS = (34121, 34122, 34123)


class VerificationError(RuntimeError):
    pass


def _request(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    expected: tuple[int, ...] = (200,),
    timeout: float = 20,
) -> tuple[int, bytes, Any]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
    except urllib.error.URLError as exc:
        raise VerificationError(f"{method} {url} failed: {exc.reason}") from exc
    if status not in expected:
        detail = raw.decode("utf-8", errors="replace")[:500]
        raise VerificationError(f"{method} {url} returned HTTP {status}: {detail}")
    parsed = None
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
    return status, raw, parsed


def _api_url(control_url: str, path: str) -> str:
    base = control_url.rstrip("/")
    if urllib.parse.urlparse(base).path.rstrip("/").endswith("/api"):
        return f"{base}{path}"
    return f"{base}/api{path}"


def _api_json(
    control_url: str,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    api_key: str | None = None,
    admin_token: str | None = None,
    node_token: str | None = None,
    extra_headers: dict[str, str] | None = None,
    expected: tuple[int, ...] = (200,),
) -> Any:
    headers: dict[str, str] = {**(extra_headers or {})}
    if node_token:
        headers["X-Node-Token"] = node_token
    elif admin_token:
        headers["Authorization"] = f"Bearer {admin_token}"
    elif api_key:
        headers["X-API-Key"] = api_key
    return _request(
        method,
        _api_url(control_url, path),
        payload=payload,
        headers=headers,
        expected=expected,
    )[2]


def _initialize_single_owner(
    control_url: str,
    *,
    bootstrap_key: str,
    username: str,
    password: str,
) -> str:
    initialized = _api_json(
        control_url,
        "POST",
        "/auth/initialize",
        payload={
            "username": username,
            "password": password,
            "bootstrap_key": bootstrap_key,
        },
        expected=(201,),
    )
    initial_token = str(initialized.get("access_token") or "")
    if not initial_token:
        raise VerificationError("owner bootstrap did not return an administrator session")

    enrollment = _api_json(
        control_url,
        "POST",
        "/auth/mfa/totp/enroll",
        payload={"current_password": password},
        admin_token=initial_token,
    )
    secret = str(enrollment.get("manual_entry_key") or "")
    if not secret:
        raise VerificationError("owner TOTP enrollment did not return a secret")
    confirmation = _api_json(
        control_url,
        "POST",
        "/auth/mfa/totp/confirm",
        payload={"code": totp_code(secret, dt.datetime.now(dt.timezone.utc))},
        admin_token=initial_token,
    )
    session = confirmation.get("session") if isinstance(confirmation, dict) else None
    owner_token = str(session.get("access_token") or "") if isinstance(session, dict) else ""
    if not owner_token or not session.get("mfa") or not session.get("step_up"):
        raise VerificationError("owner session is missing MFA or recent step-up")

    observed = _api_json(
        control_url,
        "GET",
        "/auth/session",
        admin_token=owner_token,
    )
    if (
        observed.get("username") != username
        or not observed.get("mfa")
        or not observed.get("step_up")
        or observed.get("privileged_approval_mode") != "single_owner"
        or not observed.get("is_owner")
    ):
        raise VerificationError("control plane did not recognize the MFA-authenticated single owner")
    return owner_token


def _single_owner_approval(
    control_url: str,
    *,
    owner_token: str,
    action: str,
    resource_type: str,
    resource_id: str,
    payload: dict[str, Any],
    idempotency_key: str,
) -> str:
    approval = _api_json(
        control_url,
        "POST",
        "/iam/approvals",
        payload={
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "payload": payload,
            "reason": "Isolated full-chain transfer acceptance",
            "idempotency_key": idempotency_key,
            "expires_in_seconds": 900,
        },
        admin_token=owner_token,
        expected=(202,),
    )
    if (
        approval.get("approval_mode") != "single_owner"
        or approval.get("state") != "approved"
        or approval.get("required_approvals") != 0
    ):
        raise VerificationError("single-owner approval was not immediately action-ready")
    approval_id = str(approval.get("approval_id") or "")
    if not approval_id:
        raise VerificationError("control plane did not return an approval ID")
    return approval_id


def _ensure_local_disposable(control_url: str, admin_key: str) -> None:
    parsed = urllib.parse.urlparse(control_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise VerificationError("the live verifier only accepts a loopback control URL")
    _request("GET", f"{control_url.rstrip('/')}/ready", expected=(200,), timeout=5)
    nodes = _api_json(control_url, "GET", "/nodes/?limit=1", api_key=admin_key)
    if nodes != []:
        raise VerificationError("the live verifier requires an empty disposable node registry")
    for port in PROVIDER_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                raise VerificationError(f"provider port {port} is already occupied") from exc


def _zero_hash(size: int) -> str:
    digest = hashlib.sha256()
    block = bytes(MIB)
    full_blocks, remainder = divmod(size, len(block))
    for _ in range(full_blocks):
        digest.update(block)
    if remainder:
        digest.update(block[:remainder])
    return digest.hexdigest()


def _wait_provider(port: int, process: subprocess.Popen[str], timeout: float = 45) -> None:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/agent/health"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise VerificationError(f"provider on port {port} exited with {process.returncode}")
        try:
            _request("GET", url, expected=(200,), timeout=0.5)
            return
        except VerificationError:
            time.sleep(0.1)
    raise VerificationError(f"provider on port {port} did not become healthy")


def _stop_process(process: subprocess.Popen[str] | None, *, force: bool = False) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


def _checkpoint_count(output_dir: Path) -> int:
    counts: list[int] = []
    for path in output_dir.glob("*.checkpoint.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        completed = payload.get("completed") if isinstance(payload, dict) else None
        if isinstance(completed, list):
            counts.append(len(completed))
    return max(counts, default=0)


def _parse_timestamp(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _worker_command(
    control_url: str,
    consumer_id: str,
    consumer_token: str,
    worker_id: str,
    output_dir: Path,
) -> list[str]:
    return [
        sys.executable,
        "-m",
        "app.agent.consumer_worker",
        "--control-url",
        control_url,
        "--consumer-id",
        consumer_id,
        "--node-token",
        consumer_token,
        "--worker-id",
        worker_id,
        "--output-dir",
        str(output_dir),
        "--lease-seconds",
        "60",
        "--timeout",
        "20",
        "--provider-timeout",
        "20",
        "--once",
    ]


def _decode_worker_output(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    if returncode != 0:
        raise VerificationError(
            f"restarted worker exited with {returncode}: {(stderr or stdout)[-1000:]}"
        )
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise VerificationError(f"worker returned invalid JSON: {stdout[-1000:]}") from exc
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        raise VerificationError(f"worker returned unexpected results: {payload}")
    if not results[0].get("success"):
        raise VerificationError(f"worker transfer failed: {results[0]}")
    return results[0]


def run(
    control_url: str,
    admin_key: str,
    enrollment_key: str,
    *,
    owner_username: str,
    owner_password: str | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    _ensure_local_disposable(control_url, admin_key)
    effective_owner_password = owner_password or secrets.token_urlsafe(24)
    owner_token = _initialize_single_owner(
        control_url,
        bootstrap_key=admin_key,
        username=owner_username,
        password=effective_owner_password,
    )
    suffix = hashlib.sha256(str(time.time_ns()).encode()).hexdigest()[:10]
    provider_ids = [f"e2e-provider-{index}-{suffix}" for index in range(3)]
    consumer_id = f"e2e-consumer-{suffix}"
    worker_id = f"{consumer_id}:stable"
    processes: list[subprocess.Popen[str]] = []
    provider_processes: dict[str, subprocess.Popen[str]] = {}

    with tempfile.TemporaryDirectory(prefix="vpsagg-live-transfer-") as temporary:
        root = Path(temporary) / "shared"
        output_dir = Path(temporary) / "downloads"
        root.mkdir()
        output_dir.mkdir()
        source = root / "payload.bin"
        with source.open("wb") as handle:
            handle.truncate(FILE_SIZE)

        full_digest = _zero_hash(FILE_SIZE)
        chunk_digest = _zero_hash(CHUNK_SIZE)
        content_hash = f"sha256:{full_digest}"
        tokens: dict[str, str] = {}

        try:
            node_specs = [
                *[(provider_id, "provider", "provider", "http_range") for provider_id in provider_ids],
                (consumer_id, "consumer", "consumer", "http_range"),
            ]
            for index, (node_id, name, roles, capabilities) in enumerate(node_specs):
                node = _api_json(
                    control_url,
                    "POST",
                    "/nodes/",
                    payload={
                        "name": f"Live E2E {name} {index}",
                        "node_id": node_id,
                        "ip_address": "127.0.0.1",
                        "region": "LOCAL",
                        "roles": roles,
                        "capabilities": capabilities,
                        "free_bandwidth_mbps": 1000 - index * 100,
                    },
                    api_key=enrollment_key,
                    expected=(201,),
                )
                token = str(node.get("access_token") or "")
                if not token:
                    raise VerificationError(f"node {node_id} did not receive a node token")
                tokens[node_id] = token
                approval_id = _single_owner_approval(
                    control_url,
                    owner_token=owner_token,
                    action="node.approve",
                    resource_type="node",
                    resource_id=node_id,
                    payload={},
                    idempotency_key=f"approve-{node_id}",
                )
                _api_json(
                    control_url,
                    "POST",
                    f"/nodes/{urllib.parse.quote(node_id, safe='')}/approve",
                    admin_token=owner_token,
                    extra_headers={"X-Approval-ID": approval_id},
                )
                _api_json(
                    control_url,
                    "POST",
                    "/nodes/heartbeat",
                    payload={
                        "rtt_ms": 1 + index,
                        "packet_loss_pct": 0,
                        "cpu_usage_pct": 10,
                        "memory_usage_pct": 20,
                        "free_bandwidth_mbps": 1000 - index * 100,
                        "ip_address": "127.0.0.1",
                        "region": "LOCAL",
                        "roles": roles,
                        "capabilities": capabilities,
                    },
                    node_token=token,
                )

            provider_env = {**os.environ, "VPSAGG_AGENT_QUIET": "1"}
            for provider_id, port in zip(provider_ids, PROVIDER_PORTS):
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "app.agent.provider_server",
                        "--root",
                        str(root),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--node-id",
                        provider_id,
                        "--node-token",
                        tokens[provider_id],
                    ],
                    cwd=CONTROL_PLANE_ROOT,
                    env=provider_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    start_new_session=True,
                )
                processes.append(process)
                provider_processes[provider_id] = process
            for port, process in zip(PROVIDER_PORTS, provider_processes.values()):
                _wait_provider(port, process)

            _api_json(
                control_url,
                "POST",
                "/files/manifests",
                payload={
                    "content_hash": content_hash,
                    "size_bytes": FILE_SIZE,
                    "file_name": source.name,
                    "chunk_size": CHUNK_SIZE,
                    "chunk_hashes_json": json.dumps([chunk_digest] * CHUNK_COUNT),
                    "created_by": provider_ids[0],
                },
                node_token=tokens[provider_ids[0]],
                expected=(201,),
            )
            for index, (provider_id, port) in enumerate(zip(provider_ids, PROVIDER_PORTS)):
                _api_json(
                    control_url,
                    "POST",
                    f"/providers/{urllib.parse.quote(provider_id, safe='')}/inventory?plan_pending=false",
                    payload={
                        "provider_id": provider_id,
                        "content_hash": content_hash,
                        "protocols": "http_range",
                        "endpoint_hint": f"http://127.0.0.1:{port}/agent/files/{content_hash}",
                        "max_bandwidth_mbps": 1000 - index * 100,
                        "current_load": 0,
                    },
                    node_token=tokens[provider_id],
                    expected=(201,),
                )

            request_row = _api_json(
                control_url,
                "POST",
                "/transfers/requests?auto_plan=false",
                payload={
                    "consumer_id": consumer_id,
                    "content_hash": content_hash,
                    "requested_offset": 0,
                    "requested_length": FILE_SIZE,
                    "max_parallelism": 4,
                    "idempotency_key": f"live-e2e-{suffix}",
                },
                node_token=tokens[consumer_id],
                expected=(201,),
            )
            request_id = str(request_row["request_id"])
            plan = _api_json(
                control_url,
                "POST",
                f"/transfers/requests/{urllib.parse.quote(request_id, safe='')}/plan",
                admin_token=owner_token,
                expected=(201,),
            )
            plan_id = str(plan["plan_id"])
            selected = json.loads(plan["selected_providers_json"])
            selected_ids = [str(item["provider_id"]) for item in selected]
            initial_chunks = _api_json(
                control_url,
                "GET",
                f"/transfers/plans/{urllib.parse.quote(plan_id, safe='')}/chunks",
                node_token=tokens[consumer_id],
            )
            initial_provider_by_chunk = {
                str(chunk["chunk_id"]): str(chunk["provider_id"]) for chunk in initial_chunks
            }

            if plan.get("strategy") != "multi_provider_range":
                raise VerificationError(f"expected multi_provider_range, got {plan.get('strategy')}")
            if len(selected_ids) != 3 or len(initial_chunks) != CHUNK_COUNT:
                raise VerificationError(
                    f"unexpected plan shape: providers={len(selected_ids)} chunks={len(initial_chunks)}"
                )

            auth_tokens = json.loads(plan["auth_tokens_json"])
            auth_entry = auth_tokens[provider_ids[0]]
            transfer_token = auth_entry["token"] if isinstance(auth_entry, dict) else auth_entry
            endpoint = next(
                str(item["endpoint"]) for item in selected if item["provider_id"] == provider_ids[0]
            )
            base_range_headers = {"Range": "bytes=0-1023"}
            missing_status = _request("GET", endpoint, headers=base_range_headers, expected=(401,))[0]
            wrong_scope_status = _request(
                "GET",
                endpoint,
                headers={
                    **base_range_headers,
                    "Authorization": f"Bearer {transfer_token}",
                    "X-VPSAgg-Plan-ID": f"{plan_id}-wrong",
                    "X-VPSAgg-Consumer-ID": consumer_id,
                },
                expected=(401,),
            )[0]
            correct_status, correct_body, _ = _request(
                "GET",
                endpoint,
                headers={
                    **base_range_headers,
                    "Authorization": f"Bearer {transfer_token}",
                    "X-VPSAgg-Plan-ID": plan_id,
                    "X-VPSAgg-Consumer-ID": consumer_id,
                },
                expected=(206,),
            )
            if len(correct_body) != 1024:
                raise VerificationError("authorized Provider Range returned the wrong byte count")

            down_provider = collections.Counter(initial_provider_by_chunk.values()).most_common(1)[0][0]
            _stop_process(provider_processes[down_provider])

            worker = subprocess.Popen(
                _worker_command(control_url, consumer_id, tokens[consumer_id], worker_id, output_dir),
                cwd=CONTROL_PLANE_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            processes.append(worker)
            checkpoint_deadline = time.monotonic() + 120
            checkpoint_chunks = 0
            while time.monotonic() < checkpoint_deadline:
                checkpoint_chunks = _checkpoint_count(output_dir)
                if checkpoint_chunks > 0:
                    break
                if worker.poll() is not None:
                    stdout, stderr = worker.communicate()
                    raise VerificationError(
                        f"first worker exited before crash checkpoint: {(stderr or stdout)[-1000:]}"
                    )
                time.sleep(0.02)
            if checkpoint_chunks <= 0:
                raise VerificationError("worker did not create a non-empty checkpoint before timeout")

            _stop_process(worker, force=True)
            checkpoint_chunks = _checkpoint_count(output_dir)
            crash_plan = _api_json(
                control_url,
                "GET",
                f"/transfers/plans/{urllib.parse.quote(plan_id, safe='')}",
                node_token=tokens[consumer_id],
            )
            lease_expiry = _parse_timestamp(crash_plan.get("lease_expires_at"))
            lease_unexpired = bool(lease_expiry and lease_expiry > dt.datetime.now(dt.timezone.utc))
            if (
                crash_plan.get("status") != "running"
                or crash_plan.get("claimed_by") != worker_id
                or not lease_unexpired
            ):
                raise VerificationError(f"worker was not killed under an active owned lease: {crash_plan}")
            attempt_before_restart = int(crash_plan.get("attempt_count") or 0)

            restarted = subprocess.Popen(
                _worker_command(control_url, consumer_id, tokens[consumer_id], worker_id, output_dir),
                cwd=CONTROL_PLANE_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            processes.append(restarted)
            try:
                restarted_stdout, restarted_stderr = restarted.communicate(timeout=300)
            except subprocess.TimeoutExpired as exc:
                _stop_process(restarted, force=True)
                raise VerificationError("restarted worker did not finish within 300 seconds") from exc
            worker_report = _decode_worker_output(
                restarted_stdout,
                restarted_stderr,
                int(restarted.returncode or 0),
            )

            final_plan = _api_json(
                control_url,
                "GET",
                f"/transfers/plans/{urllib.parse.quote(plan_id, safe='')}",
                node_token=tokens[consumer_id],
            )
            final_chunks = _api_json(
                control_url,
                "GET",
                f"/transfers/plans/{urllib.parse.quote(plan_id, safe='')}/chunks",
                node_token=tokens[consumer_id],
            )
            reports = _api_json(
                control_url,
                "GET",
                f"/transfers/plans/{urllib.parse.quote(plan_id, safe='')}/reports",
                admin_token=owner_token,
            )
            success_reports = [row for row in reports if row.get("success")]
            if not success_reports:
                raise VerificationError("control plane did not persist a successful report")
            report_metadata = json.loads(success_reports[-1].get("metadata_json") or "{}")
            fallback_chunks = sum(
                1
                for chunk in final_chunks
                if initial_provider_by_chunk.get(str(chunk["chunk_id"])) != str(chunk["provider_id"])
            )
            successful_providers = {
                str(chunk["provider_id"]) for chunk in final_chunks if chunk.get("status") == "completed"
            }
            resumed_chunks = int(report_metadata.get("resumed_chunk_count") or 0)
            full_hash_verified = bool(report_metadata.get("full_hash_verified"))
            attempt_preserved = int(final_plan.get("attempt_count") or 0) == attempt_before_restart

            result = {
                "strategy": plan["strategy"],
                "providers_selected": len(selected_ids),
                "chunks": len(final_chunks),
                "fallback_chunks": fallback_chunks,
                "checkpoint_chunks_before_restart": checkpoint_chunks,
                "resumed_chunks": resumed_chunks,
                "successful_providers_after_fallback": len(successful_providers),
                "full_hash_verified": full_hash_verified,
                "plan_status": final_plan.get("status"),
                "hmac_missing_token_status": missing_status,
                "hmac_wrong_scope_status": wrong_scope_status,
                "hmac_valid_range_status": correct_status,
                "lease_unexpired_at_restart": lease_unexpired,
                "attempt_count_preserved": attempt_preserved,
                "stopped_provider": down_provider,
                "worker_report_success": bool(worker_report.get("success")),
                "owner_mfa_step_up": True,
                "single_owner_approvals": len(node_specs),
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }
            required = {
                "fallback": fallback_chunks > 0,
                "checkpoint": checkpoint_chunks > 0,
                "resume": resumed_chunks > 0,
                "providers": len(successful_providers) >= 2,
                "hash": full_hash_verified,
                "completed": final_plan.get("status") == "completed",
                "attempt": attempt_preserved,
            }
            failed = [name for name, passed in required.items() if not passed]
            if failed:
                raise VerificationError(f"live transfer acceptance failed {failed}: {result}")
            return result
        finally:
            for process in reversed(processes):
                _stop_process(process)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--control-url",
        default=os.environ.get("VPSAGG_CONTROL_URL", "http://127.0.0.1:34113"),
    )
    parser.add_argument(
        "--admin-key",
        default=os.environ.get("VPSAGG_ADMIN_KEY", "admin-e2e"),
    )
    parser.add_argument(
        "--enrollment-key",
        default=os.environ.get("VPSAGG_ENROLLMENT_KEY", "node-e2e"),
    )
    parser.add_argument(
        "--owner-username",
        default=os.environ.get("VPSAGG_OWNER_USERNAME", "owner"),
    )
    parser.add_argument(
        "--owner-password",
        default=os.environ.get("VPSAGG_OWNER_PASSWORD") or None,
    )
    args = parser.parse_args()
    try:
        result = run(
            args.control_url,
            args.admin_key,
            args.enrollment_key,
            owner_username=args.owner_username,
            owner_password=args.owner_password,
        )
    except Exception as exc:
        print(
            json.dumps(
                {"success": False, "error": type(exc).__name__, "detail": str(exc)},
                ensure_ascii=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"success": True, **result}, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
