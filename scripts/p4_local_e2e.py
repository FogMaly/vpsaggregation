#!/usr/bin/env python3
"""Stage P4 Local Full-Pipeline E2E Validation Harness (WSL + Docker).

Spins up an isolated local topology with VPSAGG_DISABLE_ENV_FILES=1:
  - PostgreSQL 16 (migrated via Alembic to 20261205_0053)
  - Control Plane (uvicorn main:app, private Provider CA)
  - 3 Rust `fognas-provider` containers (--disable-v1, native rustls TLS on :18444)
  - 2 Rust `fognas-consumer` containers (p4-client-a, p4-client-b simulating two NAS clients)

Verifies all 6 P4 acceptance criteria:
  (1) A -> B 1 GiB client-to-client transfer over relay-v2, SHA-256 identical
  (2) Panel `pause_receive` -> B refuses new sessions (409 target_receive_paused) -> `resume_receive` -> recovers
  (3) `set_limits` takes effect dynamically (status + persisted consumer-limits.json)
  (4) Client A drains 1 relay -> new sessions exclude that relay -> undrain restores it
  (5) Retired desktop / v1 / landings-audit endpoints return 404 or 410
  (6) Restart 1 provider mid-transfer (512 MiB) -> transfer retries on remaining relays & matches SHA-256

Never prints node tokens, API keys, or private keys.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


NET_NAME = "fognas-p4-net"
NET_SUBNET = "172.29.0.0/24"
NET_GW = "172.29.0.1"
PG_IP = "172.29.0.10"
CP_PORT = 34099
CP_HOST_URL = f"http://127.0.0.1:{CP_PORT}"
CP_CONTAINER_URL = f"http://{NET_GW}:{CP_PORT}"

PG_CONTAINER = "fognas-p4-pg"
PROV_SPECS = [
    ("p4-relay-1", "fognas-p4-prov-1", "172.29.0.11", "JP"),
    ("p4-relay-2", "fognas-p4-prov-2", "172.29.0.12", "SG"),
    ("p4-relay-3", "fognas-p4-prov-3", "172.29.0.13", "FR"),
]
CLIENT_SPECS = [
    ("p4-client-a", "fognas-p4-client-a", "172.29.0.21"),
    ("p4-client-b", "fognas-p4-client-b", "172.29.0.22"),
]


def run(cmd: list[str], *, check: bool = True, env: dict[str, str] | None = None, cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, text=True, capture_output=True, env=env, cwd=cwd)


def http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
    ca_file: str | None = None,
) -> tuple[int, Any]:
    hdrs = {"Accept": "application/json", **(headers or {})}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    handlers: list[Any] = [urllib.request.ProxyHandler({})]
    if url.startswith("https://"):
        ctx = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            return int(resp.status), json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            data = {"raw": raw.decode("utf-8", errors="replace")}
        return int(exc.code), data


def generate_ca(cert_dir: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FogNAS P4 Local Test CA")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    ca_crt = cert_dir / "ca.crt"
    ca_key = cert_dir / "ca.key"
    ca_crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    ca_key.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    os.chmod(ca_key, 0o600)
    return ca_crt, ca_key


def generate_provider_csr(node_id: str, out_key_path: Path) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    out_key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    os.chmod(out_key_path, 0o600)
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)]))
        .sign(key, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM).decode("ascii")


def write_deterministic_file(path: Path, size_bytes: int, seed_tag: bytes) -> str:
    """Write a fast, high-entropy deterministic test file and return `sha256:<hex>`."""
    h = hashlib.sha256()
    # Generate 16 distinct 1 MiB blocks via BLAKE2/SHA-256 expansion so content is incompressible & fast
    blocks: list[bytes] = []
    for i in range(16):
        chunk = bytearray(1024 * 1024)
        base = hashlib.sha256(seed_tag + i.to_bytes(4, "big")).digest()
        # Fill 1 MiB with unique 32-byte slices
        pos = 0
        seq = 0
        while pos < len(chunk):
            block_h = hashlib.sha256(base + seq.to_bytes(4, "big")).digest()
            # Replicate 32 bytes x 256 = 8 KiB per hash (super fast, ~300 MB/s in Python)
            seg = block_h * 256
            take = min(len(seg), len(chunk) - pos)
            chunk[pos : pos + take] = seg[:take]
            pos += take
            seq += 1
        blocks.append(bytes(chunk))

    written = 0
    idx = 0
    with path.open("wb") as f:
        while written < size_bytes:
            blk = blocks[idx % len(blocks)]
            take = min(len(blk), size_bytes - written)
            view = blk if take == len(blk) else blk[:take]
            f.write(view)
            h.update(view)
            written += take
            idx += 1
    return "sha256:" + h.hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(4 * 1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return "sha256:" + h.hexdigest()


def cleanup(cp_proc: subprocess.Popen[str] | None, workdir: Path) -> None:
    if cp_proc is not None and cp_proc.poll() is None:
        cp_proc.terminate()
        try:
            cp_proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            cp_proc.kill()
    names = [PG_CONTAINER] + [c for _, c, _, _ in PROV_SPECS] + [c for _, c, _ in CLIENT_SPECS]
    run(["docker", "rm", "-f", *names], check=False)
    run(["docker", "network", "rm", NET_NAME], check=False)
    shutil.rmtree(workdir, ignore_errors=True)


def wait_for_command_done(
    admin_headers: dict[str, str],
    node_id: str,
    cmd_id: str,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code, items = http_json("GET", f"{CP_HOST_URL}/api/clients/{node_id}/commands?limit=30", headers=admin_headers)
        assert code == 200, (code, items)
        for item in items:
            if item.get("id") == cmd_id and item.get("status") in {"done", "failed", "expired"}:
                return item
        time.sleep(0.25)
    raise TimeoutError(f"Command {cmd_id} on {node_id} did not finish within {timeout}s")


def wait_for_transfer_terminal(
    admin_headers: dict[str, str],
    job_id: str,
    timeout: float = 240.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        code, data = http_json("GET", f"{CP_HOST_URL}/api/relay-v2/transfers/{job_id}", headers=admin_headers)
        assert code == 200, (code, data)
        last = data
        if data.get("status") in {"landed", "failed"}:
            return data
        time.sleep(0.5)
    raise TimeoutError(f"Transfer {job_id} timed out; last={last}")


def find_landed_file(root: Path, filename: str, expected_sha: str) -> Path:
    cas_name = expected_sha.replace(":", "_")
    for wanted in (filename, cas_name):
        for p in root.rglob(wanted):
            if p.is_file():
                return p
    raise FileNotFoundError(f"Landed file ({filename} / {cas_name}) not found under {root}; entries={list(root.rglob('*'))}")


def main() -> int:
    cp_root = Path(os.environ.get("P4_CP_ROOT", "/root/p2_repo/control-plane"))
    venv_bin = Path(os.environ.get("P4_VENV_BIN", "/root/fognas-cp-venv/bin"))
    artifacts_dir = Path(os.environ.get("P4_ARTIFACTS_DIR", "/root/p2_artifacts"))
    provider_bin = artifacts_dir / "fognas-provider"
    consumer_bin = artifacts_dir / "fognas-consumer"

    for p in (cp_root / "main.py", provider_bin, consumer_bin):
        if not p.is_file():
            print(f"ERROR: required artifact missing: {p}", file=sys.stderr)
            return 2

    workdir = Path("/tmp/fognas-p4")
    cp_proc: subprocess.Popen[str] | None = None
    cleanup(None, workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    cert_dir = workdir / "certs"
    cert_dir.mkdir(parents=True, exist_ok=True)

    api_key = "p4test-" + secrets.token_hex(24)
    jwt_secret = secrets.token_hex(32)
    admin_h = {"X-API-Key": api_key}

    try:
        print("=== [P4 Setup] 1. Creating Docker bridge network & PostgreSQL 16 ===")
        run(["docker", "network", "create", "--subnet", NET_SUBNET, "--gateway", NET_GW, NET_NAME])
        run([
            "docker", "run", "-d", "--name", PG_CONTAINER,
            "--network", NET_NAME, "--ip", PG_IP,
            "-e", "POSTGRES_USER=pgtest",
            "-e", "POSTGRES_PASSWORD=pgtest",
            "-e", "POSTGRES_DB=vpsagg_p4",
            "postgres:16-alpine",
        ])
        for _ in range(40):
            res = run(["docker", "exec", PG_CONTAINER, "pg_isready", "-U", "pgtest"], check=False)
            if res.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("PostgreSQL did not become ready")

        db_url = f"postgresql+asyncpg://pgtest:pgtest@{PG_IP}:5432/vpsagg_p4"
        base_env = {
            **os.environ,
            "VPSAGG_DISABLE_ENV_FILES": "1",
            "CP_ENVIRONMENT": "local",
            "CP_DB_URL": db_url,
            "VPSAGG_MIGRATION_DATABASE_URL": db_url,
            "CP_API_API_KEYS": api_key,
            "CP_API_SECRET_KEY": jwt_secret,
            "CP_DATA_PLANE_DIRECT_HTTPS_ENABLED": "true",
            "CP_TRANSFER_PROVIDER_CA_FILE": str(cert_dir / "ca.crt"),
            "CP_TRANSFER_PROVIDER_CA_KEY_FILE": str(cert_dir / "ca.key"),
            "CP_API_HOST": "0.0.0.0",
            "CP_API_PORT": str(CP_PORT),
        }

        print("=== [P4 Setup] 2. Running Alembic upgrade head (20261205_0053) ===")
        mig = run([str(venv_bin / "alembic"), "upgrade", "head"], env=base_env, cwd=str(cp_root))
        print(mig.stderr.strip().splitlines()[-1] if mig.stderr.strip() else "alembic ok")

        print("=== [P4 Setup] 3. Generating private Provider CA & starting Control Plane ===")
        ca_crt, _ = generate_ca(cert_dir)
        cp_log = (workdir / "control-plane.log").open("w", encoding="utf-8")
        cp_proc = subprocess.Popen(
            [str(venv_bin / "uvicorn"), "main:app", "--host", "0.0.0.0", "--port", str(CP_PORT)],
            cwd=str(cp_root),
            env=base_env,
            stdout=cp_log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for _ in range(60):
            try:
                code, health = http_json("GET", f"{CP_HOST_URL}/health", timeout=2.0)
                if code == 200 and health.get("status") == "healthy":
                    print(f"Control plane healthy: schema={health['release']['schema_revision']} release={health['release']['release_id']}")
                    break
            except Exception:
                pass
            if cp_proc.poll() is not None:
                raise RuntimeError(f"Control plane exited early:\n{(workdir / 'control-plane.log').read_text()}")
            time.sleep(0.5)
        else:
            raise RuntimeError("Control plane did not become healthy")

        print("=== [P4 Setup] 4. Registering 3 relays + storage pool + 2 NAS clients & minting TLS certs ===")
        code, pool = http_json(
            "POST",
            f"{CP_HOST_URL}/api/resource-pools/",
            headers=admin_h,
            payload={
                "name": "P4 Local Storage Pool",
                "pool_type": "storage",
                "enabled": True,
            },
        )
        assert code in (200, 201), (code, pool)
        pool_id = pool["pool_id"]

        tokens: dict[str, str] = {}
        for nid, cname, ip, region in PROV_SPECS:
            code, reg = http_json(
                "POST",
                f"{CP_HOST_URL}/api/nodes/",
                headers=admin_h,
                payload={
                    "node_id": nid,
                    "name": f"P4 Relay {region}",
                    "ip_address": ip,
                    "region": region,
                    "role": "provider",
                    "roles": "provider,relay,storage",
                },
            )
            assert code == 201, (nid, code, reg)
            tokens[nid] = reg["access_token"]
            code, _ = http_json("POST", f"{CP_HOST_URL}/api/nodes/{nid}/approve", headers=admin_h)
            assert code == 200, (nid, code)
            code, _ = http_json(
                "PUT",
                f"{CP_HOST_URL}/api/resource-pools/{pool_id}/members/{nid}",
                headers=admin_h,
                payload={"enabled": True, "priority": 0, "allocation_ratio": 1.0},
            )
            assert code in (200, 201), (nid, code)
            # D12 bug (b) live verification: sign cert via node's OWN token at /api/nodes/self/provider-certificate
            p_cert_dir = workdir / f"prov-{nid}" / "certs"
            p_data_dir = workdir / f"prov-{nid}" / "data"
            p_cert_dir.mkdir(parents=True, exist_ok=True)
            p_data_dir.mkdir(parents=True, exist_ok=True)
            csr_pem = generate_provider_csr(nid, p_cert_dir / "server.key")
            code, cert_resp = http_json(
                "POST",
                f"{CP_HOST_URL}/api/nodes/self/provider-certificate",
                headers={"X-Node-Token": tokens[nid]},
                payload={"csr_pem": csr_pem},
            )
            assert code == 200, (nid, code, cert_resp)
            (p_cert_dir / "server.crt").write_text(cert_resp["certificate_pem"], encoding="utf-8")
            shutil.copyfile(ca_crt, p_cert_dir / "ca.crt")
            # Send active node heartbeat
            code, _ = http_json(
                "POST",
                f"{CP_HOST_URL}/api/nodes/heartbeat",
                headers={"X-Node-Token": tokens[nid]},
                payload={"cpu_usage_pct": 10.0, "memory_usage_pct": 20.0, "free_bandwidth_mbps": 1000.0},
            )
            assert code == 200, (nid, code)

            # Start real Rust fognas-provider container (--disable-v1, native rustls TLS)
            run([
                "docker", "run", "-d", "--name", cname,
                "--network", NET_NAME, "--ip", ip,
                "-v", f"{provider_bin}:/usr/local/bin/fognas-provider:ro",
                "-v", f"{p_cert_dir}:/certs:ro",
                "-v", f"{p_data_dir}:/data",
                "alpine:3.20",
                "/usr/local/bin/fognas-provider",
                "--host", "0.0.0.0",
                "--port", "18444",
                "--disable-v1",
                "--tls-cert", "/certs/server.crt",
                "--tls-key", "/certs/server.key",
                "--control-url", CP_CONTAINER_URL,
                "--node-id", nid,
                "--node-token", tokens[nid],
                "--endpoint-base", f"https://{ip}:18444",
                "--root", "/data",
                "--relay-max-ram-mib", "256",
                "--relay-max-spill-mib", "2048",
            ])

        for nid, cname, ip in CLIENT_SPECS:
            code, reg = http_json(
                "POST",
                f"{CP_HOST_URL}/api/nodes/",
                headers=admin_h,
                payload={
                    "node_id": nid,
                    "name": f"P4 NAS {nid}",
                    "ip_address": ip,
                    "region": "CN",
                    "role": "client",
                    "roles": "client,consumer",
                    "tags": "nas",
                },
            )
            assert code == 201, (nid, code, reg)
            tokens[nid] = reg["access_token"]
            code, _ = http_json("POST", f"{CP_HOST_URL}/api/nodes/{nid}/approve", headers=admin_h)
            assert code == 200, (nid, code)
            code, _ = http_json(
                "POST",
                f"{CP_HOST_URL}/api/nodes/heartbeat",
                headers={"X-Node-Token": tokens[nid]},
                payload={"cpu_usage_pct": 8.0, "memory_usage_pct": 25.0},
            )
            assert code == 200, (nid, code)

            c_data = workdir / f"client-{nid}" / "data"
            c_state = workdir / f"client-{nid}" / "state"
            c_data.mkdir(parents=True, exist_ok=True)
            c_state.mkdir(parents=True, exist_ok=True)
            run([
                "docker", "run", "-d", "--name", cname,
                "--network", NET_NAME, "--ip", ip,
                "-v", f"{consumer_bin}:/usr/local/bin/fognas-consumer:ro",
                "-v", f"{cert_dir}:/certs:ro",
                "-v", f"{c_data}:/data",
                "-v", f"{c_state}:/state",
                "alpine:3.20",
                "/usr/local/bin/fognas-consumer",
                "--control-url", CP_CONTAINER_URL,
                "--node-id", nid,
                "--node-token", tokens[nid],
                "--output-dir", "/data",
                "--state-root", "/state",
                "--provider-ca-file", "/certs/ca.crt",
                "--modes", "relay_v2",
                "--poll-interval-secs", "1",
                "--landing-audit-hours", "0",
            ])

        print("=== [P4 Setup] 5. Waiting for 3 Rust providers (relay_v2:true, 410 v1) & 2 consumers online ===")
        for nid, _, ip, _ in PROV_SPECS:
            for _ in range(30):
                try:
                    code, h = http_json("GET", f"https://{ip}:18444/agent/health", ca_file=str(ca_crt), timeout=2.0)
                    if code == 200 and h.get("relay_v2") is True:
                        v1_code, _ = http_json("GET", f"https://{ip}:18444/agent/files/probe", ca_file=str(ca_crt), timeout=2.0)
                        assert v1_code == 410, f"Expected 410 on disabled v1 route for {nid}, got {v1_code}"
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError(f"Provider {nid} did not come up healthy")

        for _ in range(40):
            code, rel_summary = http_json("GET", f"{CP_HOST_URL}/api/relays", headers=admin_h)
            _, cli_summary = http_json("GET", f"{CP_HOST_URL}/api/clients", headers=admin_h)
            sched = rel_summary.get("summary", {}).get("schedulable_relays", 0)
            c_list = cli_summary.get("clients", [])
            clients_ready = len(c_list) == 2 and all(
                c.get("consumer_online") and c.get("command_poller_online") for c in c_list
            )
            if sched == 3 and clients_ready:
                print(f"Topology READY: schedulable_relays={sched}, clients_online=2/2")
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"Topology not ready: relays={rel_summary}, clients={cli_summary}")

        # ------------------------------------------------------------------
        # Criterion (5): Old desktop / v1 / landings-audit return 404 or 410
        # ------------------------------------------------------------------
        print("=== [P4 Test 5] Verifying retired desktop / v1 / landings-audit routes return 404/410 ===")
        retired = [
            ("GET", "/api/desktop/devices"),
            ("GET", "/api/desktop/files"),
            ("POST", "/api/desktop/uploads/init"),
            ("GET", "/api/files"),
            ("GET", "/api/transfers"),
            ("GET", "/api/distributions"),
            ("GET", "/api/storage-connectors"),
            ("GET", "/api/relay-v2/landings-audit"),
            ("POST", "/api/relay-v2/landings-audit"),
            ("GET", "/api/desktop/relay-v2/landings-audit"),
        ]
        for method, path in retired:
            code, _ = http_json(method, f"{CP_HOST_URL}{path}", headers=admin_h)
            assert code in (404, 410), f"{method} {path} returned {code}, expected 404/410"
        print(f"PASS [Test 5]: all {len(retired)} retired endpoints returned 404/410")

        # ------------------------------------------------------------------
        # Criterion (1): A -> B 1 GiB client-to-client transfer, SHA-256 match
        # ------------------------------------------------------------------
        print("=== [P4 Test 1] Generating 1 GiB file on client-a and transferring A -> B over 3 relays ===")
        client_a_data = workdir / "client-p4-client-a" / "data"
        client_b_data = workdir / "client-p4-client-b" / "data"
        src_1g = client_a_data / "p4-1gib-test.bin"
        t0 = time.monotonic()
        expected_sha_1g = write_deterministic_file(src_1g, 1024 * 1024 * 1024, b"p4-1gib")
        print(f"Generated 1 GiB in {time.monotonic() - t0:.2f}s ({expected_sha_1g[:23]}...)")

        t_xfer = time.monotonic()
        code, tr1 = http_json(
            "POST",
            f"{CP_HOST_URL}/api/relay-v2/transfers",
            headers=admin_h,
            payload={
                "source_node_id": "p4-client-a",
                "target_node_id": "p4-client-b",
                "source_path": "/data/p4-1gib-test.bin",
            },
        )
        assert code == 201, (code, tr1)
        job1_id = tr1["transfer_job_id"]
        res1 = wait_for_transfer_terminal(admin_h, job1_id, timeout=240.0)
        elapsed_1g = time.monotonic() - t_xfer
        assert res1["status"] == "landed", f"1 GiB transfer failed: {res1}"
        landed_1g = find_landed_file(client_b_data, "p4-1gib-test.bin", expected_sha_1g)
        assert landed_1g.stat().st_size == 1024 * 1024 * 1024
        actual_sha_1g = sha256_file(landed_1g)
        assert actual_sha_1g == expected_sha_1g, f"SHA-256 mismatch: {actual_sha_1g} != {expected_sha_1g}"
        mbps_1g = (1024 * 8) / max(elapsed_1g, 0.1)
        print(f"PASS [Test 1]: A -> B 1 GiB landed in {elapsed_1g:.2f}s (~{mbps_1g:.1f} Mbps), SHA-256 verified identical!")
        # Remove 1 GiB copies now to keep /tmp disk lean for subsequent tests
        src_1g.unlink(missing_ok=True)
        landed_1g.unlink(missing_ok=True)

        # ------------------------------------------------------------------
        # Criterion (2): pause_receive -> B refuses new sessions -> resume_receive -> recovers
        # ------------------------------------------------------------------
        print("=== [P4 Test 2] Testing pause_receive -> reject new session -> resume_receive -> recover ===")
        code, pause_cmd = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/p4-client-b/commands",
            headers=admin_h,
            payload={"kind": "pause_receive", "args": {}},
        )
        assert code == 201, (code, pause_cmd)
        pause_done = wait_for_command_done(admin_h, "p4-client-b", pause_cmd["id"])
        assert pause_done["status"] == "done" and pause_done["result"]["paused_receive"] is True, pause_done

        src_small = client_a_data / "p4-resume-16m.bin"
        sha_small = write_deterministic_file(src_small, 16 * 1024 * 1024, b"p4-resume")

        code, refused = http_json(
            "POST",
            f"{CP_HOST_URL}/api/relay-v2/transfers",
            headers=admin_h,
            payload={
                "source_node_id": "p4-client-a",
                "target_node_id": "p4-client-b",
                "source_path": "/data/p4-resume-16m.bin",
            },
        )
        assert code == 409 and refused.get("detail") == "target_receive_paused", (code, refused)

        code, resume_cmd = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/p4-client-b/commands",
            headers=admin_h,
            payload={"kind": "resume_receive", "args": {}},
        )
        assert code == 201, (code, resume_cmd)
        resume_done = wait_for_command_done(admin_h, "p4-client-b", resume_cmd["id"])
        assert resume_done["status"] == "done" and resume_done["result"]["paused_receive"] is False, resume_done

        code, tr2 = http_json(
            "POST",
            f"{CP_HOST_URL}/api/relay-v2/transfers",
            headers=admin_h,
            payload={
                "source_node_id": "p4-client-a",
                "target_node_id": "p4-client-b",
                "source_path": "/data/p4-resume-16m.bin",
            },
        )
        assert code == 201, (code, tr2)
        res2 = wait_for_transfer_terminal(admin_h, tr2["transfer_job_id"], timeout=60.0)
        assert res2["status"] == "landed", res2
        landed_small = find_landed_file(client_b_data, "p4-resume-16m.bin", sha_small)
        assert sha256_file(landed_small) == sha_small
        print("PASS [Test 2]: pause_receive rejected new session (409 target_receive_paused), resume_receive restored 16 MiB delivery!")

        # ------------------------------------------------------------------
        # Criterion (3): set_limits takes effect and persists to disk
        # ------------------------------------------------------------------
        print("=== [P4 Test 3] Testing set_limits (max_sessions=2, lane_cap=5) + status readback + persistence ===")
        code, lim_cmd = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/p4-client-b/commands",
            headers=admin_h,
            payload={"kind": "set_limits", "args": {"max_sessions": 2, "lane_cap": 5}},
        )
        assert code == 201, (code, lim_cmd)
        lim_done = wait_for_command_done(admin_h, "p4-client-b", lim_cmd["id"])
        assert lim_done["status"] == "done", lim_done

        code, st_cmd = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/p4-client-b/commands",
            headers=admin_h,
            payload={"kind": "status", "args": {}},
        )
        assert code == 201, (code, st_cmd)
        st_done = wait_for_command_done(admin_h, "p4-client-b", st_cmd["id"])
        assert st_done["status"] == "done", st_done
        st_res = st_done["result"]
        assert st_res["max_sessions"] == 2 and st_res["lane_cap"] == 5, st_res
        assert st_res["recv_lane_cap"] == 5 and st_res["send_lane_cap"] == 5, st_res

        limits_json_path = workdir / "client-p4-client-b" / "state" / "consumer-limits.json"
        assert limits_json_path.is_file(), f"Missing {limits_json_path}"
        persisted = json.loads(limits_json_path.read_text(encoding="utf-8"))
        assert persisted["max_sessions"] == 2 and persisted["lane_cap"] == 5, persisted
        print(f"PASS [Test 3]: set_limits applied (max_sessions=2, lane_cap=5), confirmed by status & persisted JSON!")

        # ------------------------------------------------------------------
        # Criterion (4): Client A drains 1 relay -> new sessions exclude it
        # ------------------------------------------------------------------
        print("=== [P4 Test 4] Client A drains p4-relay-1 -> verifying new session excludes it ===")
        code, drain_res = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/self/relay-actions",
            headers={"X-Node-Token": tokens["p4-client-a"]},
            payload={"relay_id": "p4-relay-1", "action": "drain", "reason": "p4-client-drain-test"},
        )
        assert code == 200 and drain_res.get("relay_drained") is True, (code, drain_res)

        src_drain = client_a_data / "p4-drain-16m.bin"
        sha_drain = write_deterministic_file(src_drain, 16 * 1024 * 1024, b"p4-drain")
        code, tr4 = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/self/transfers",
            headers={"X-Node-Token": tokens["p4-client-a"]},
            payload={"target_node_id": "p4-client-b", "source_path": "/data/p4-drain-16m.bin"},
        )
        assert code == 201, (code, tr4)
        res4 = wait_for_transfer_terminal(admin_h, tr4["transfer_job_id"], timeout=60.0)
        assert res4["status"] == "landed", res4
        tid4 = res4["transfer_id"]
        code, sess_data = http_json("GET", f"{CP_HOST_URL}/api/relay-v2/sessions?limit=50", headers=admin_h)
        assert code == 200
        sess4 = next(s for s in sess_data["sessions"] if s["transfer_id"] == tid4)
        assert "p4-relay-1" not in sess4["provider_ids"], f"Drained relay selected! providers={sess4['provider_ids']}"
        assert sorted(sess4["provider_ids"]) == ["p4-relay-2", "p4-relay-3"], sess4["provider_ids"]
        assert sha256_file(find_landed_file(client_b_data, "p4-drain-16m.bin", sha_drain)) == sha_drain

        # Restore p4-relay-1 and restore higher lane_cap for Test 6
        code, undrain_res = http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/self/relay-actions",
            headers={"X-Node-Token": tokens["p4-client-a"]},
            payload={"relay_id": "p4-relay-1", "action": "undrain"},
        )
        assert code == 200 and undrain_res.get("relay_drained") is False, (code, undrain_res)
        http_json(
            "POST",
            f"{CP_HOST_URL}/api/clients/p4-client-b/commands",
            headers=admin_h,
            payload={"kind": "set_limits", "args": {"max_sessions": 8, "lane_cap": 12}},
        )
        print(f"PASS [Test 4]: p4-relay-1 excluded after client A drain (session used {sess4['provider_ids']}), then restored!")

        # ------------------------------------------------------------------
        # Criterion (6): Restart 1 provider mid-transfer -> retries & succeeds
        # ------------------------------------------------------------------
        print("=== [P4 Test 6] Starting 512 MiB transfer & restarting p4-relay-2 mid-flight ===")
        # Refresh node heartbeats so nothing approaches staleness during long run
        for nid, _, _, _ in PROV_SPECS:
            http_json(
                "POST",
                f"{CP_HOST_URL}/api/nodes/heartbeat",
                headers={"X-Node-Token": tokens[nid]},
                payload={"cpu_usage_pct": 12.0, "memory_usage_pct": 22.0, "free_bandwidth_mbps": 1000.0},
            )
        src_failover = client_a_data / "p4-failover-512m.bin"
        sha_failover = write_deterministic_file(src_failover, 512 * 1024 * 1024, b"p4-failover")

        t6 = time.monotonic()
        code, tr6 = http_json(
            "POST",
            f"{CP_HOST_URL}/api/relay-v2/transfers",
            headers=admin_h,
            payload={
                "source_node_id": "p4-client-a",
                "target_node_id": "p4-client-b",
                "source_path": "/data/p4-failover-512m.bin",
            },
        )
        assert code == 201, (code, tr6)
        job6_id = tr6["transfer_job_id"]

        # Wait until transfer enters `sending` (relay-v2 session actively streaming), then restart provider 2!
        restarted = False
        deadline = time.monotonic() + 240.0
        final6: dict[str, Any] = {}
        while time.monotonic() < deadline:
            code, st6 = http_json("GET", f"{CP_HOST_URL}/api/relay-v2/transfers/{job6_id}", headers=admin_h)
            assert code == 200, (code, st6)
            final6 = st6
            if not restarted and st6.get("status") == "sending":
                print("  -> Transfer is actively streaming; restarting container fognas-p4-prov-2 NOW!")
                run(["docker", "restart", "-t", "0", "fognas-p4-prov-2"])
                restarted = True
                print("  -> fognas-p4-prov-2 restarted; waiting for retry & completion...")
            if st6.get("status") in {"landed", "failed"}:
                break
            time.sleep(0.25)

        assert restarted, "Transfer finished or stalled before we triggered mid-flight provider restart"
        assert final6.get("status") == "landed", f"Failover transfer did not recover: {final6}"
        landed_failover = find_landed_file(client_b_data, "p4-failover-512m.bin", sha_failover)
        assert landed_failover.stat().st_size == 512 * 1024 * 1024
        assert sha256_file(landed_failover) == sha_failover
        print(f"PASS [Test 6]: 512 MiB transfer survived mid-flight provider restart in {time.monotonic() - t6:.2f}s with identical SHA-256!")

        print("\n=== ALL 6 P4 LOCAL E2E ACCEPTANCE CRITERIA PASSED ===")
        return 0
    except Exception as exc:
        print(f"\nP4 E2E FAILED: {exc}", file=sys.stderr)
        if (workdir / "control-plane.log").is_file():
            tail = (workdir / "control-plane.log").read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            print("--- control-plane.log tail ---\n" + "\n".join(tail), file=sys.stderr)
        for cname in [c for _, c, _, _ in PROV_SPECS] + [c for _, c, _ in CLIENT_SPECS]:
            logs = run(["docker", "logs", "--tail", "25", cname], check=False)
            if logs.stdout or logs.stderr:
                print(f"--- {cname} logs ---\n{logs.stdout}{logs.stderr}", file=sys.stderr)
        return 1
    finally:
        print("=== [P4 Cleanup] Removing all P4 containers, network, and temp files ===")
        cleanup(cp_proc, workdir)


if __name__ == "__main__":
    raise SystemExit(main())
