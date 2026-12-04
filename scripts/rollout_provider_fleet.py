#!/usr/bin/env python3
"""Dynamic fleet rollout tool for FogNAS external transport providers.

Security invariants:
- Fail-closed target scoping: operators MUST explicitly specify ``--pool <pool_id>``
  or ``--node <node_id>`` (or ``--nodes-file <path>``). The tool refuses to SSH
  to unscoped self-registered rows in the database.
- Removes the legacy hardcoded 15-node cap while rejecting loopback, unspecified,
  link-local, and (by default) private SSH target IPs.
- Enforces StrictHostKeyChecking=yes and dry-run by default (--apply required).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import ipaddress
import shlex
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_ROOT = REPO_ROOT / "control-plane" / "app" / "agent"
DEFAULT_PROVIDER_FILES = (
    "data_endpoint_policy.py",
    "provider_runtime.py",
    "provider_server.py",
    "provider_sync.py",
    "transfer_auth.py",
)


def require_explicit_target_scope(
    *,
    pool_id: str | None = None,
    only_nodes: Sequence[str] | None = None,
) -> None:
    """Refuse to run unscoped SSH rollouts across arbitrary database nodes."""
    has_pool = bool(str(pool_id or "").strip())
    has_nodes = bool([n for n in (only_nodes or ()) if str(n).strip()])
    if not has_pool and not has_nodes:
        raise ValueError(
            "Explicit target scope is required: pass --pool <storage_pool_id>, "
            "--node <node_id>, or --nodes-file <path> so SSH never targets untrusted rows"
        )


def build_provider_query(
    *,
    include_cn: bool = False,
    pool_id: str | None = None,
    only_nodes: Sequence[str] | None = None,
) -> str:
    """Build a scoped SQL query to dynamically discover authorized healthy Provider nodes."""
    require_explicit_target_scope(pool_id=pool_id, only_nodes=only_nodes)
    clauses = [
        "n.node_id <> 'fs-cp-upload-relay'",
        "COALESCE(n.role, '') <> 'internal_relay'",
        "(LOWER(COALESCE(n.role, '')) = 'provider' OR LOWER(COALESCE(n.roles, '')) LIKE '%provider%')",
        "d.provider_status = 'healthy'",
        "d.reported_up = true",
    ]
    if not include_cn:
        clauses.append("UPPER(COALESCE(n.region, '')) NOT LIKE 'CN%'")
    if pool_id and str(pool_id).strip():
        safe_pool = str(pool_id).strip().replace("'", "''")
        clauses.append(
            f"EXISTS (SELECT 1 FROM resource_pool_members rpm "
            f"JOIN resource_pools rp ON rp.pool_id = rpm.pool_id "
            f"WHERE rpm.node_id = n.node_id AND rpm.enabled = true AND rpm.allocation_ratio > 0 "
            f"AND rp.enabled = true AND rp.pool_id = '{safe_pool}')"
        )
    cleaned_nodes = [str(item).strip() for item in (only_nodes or ()) if str(item).strip()]
    if cleaned_nodes:
        quoted = ", ".join("'" + item.replace("'", "''") + "'" for item in cleaned_nodes)
        clauses.append(f"n.node_id IN ({quoted})")

    where_sql = " AND ".join(clauses)
    return (
        "SELECT n.node_id, n.ip_address "
        "FROM nodes n "
        "JOIN node_data_plane_status d ON d.node_id = n.node_id "
        f"WHERE {where_sql} "
        "ORDER BY n.node_id"
    )


def _validate_ssh_target_ip(node_id: str, raw_ip: str, *, allow_private_ip: bool = False) -> str:
    ip_text = str(raw_ip or "").strip().strip("[]")
    try:
        parsed = ipaddress.ip_address(ip_text)
    except ValueError as exc:
        raise RuntimeError(f"Refusing SSH to node '{node_id}': non-IP address {raw_ip!r}") from exc
    if parsed.is_unspecified or parsed.is_loopback or parsed.is_link_local or parsed.is_multicast:
        raise RuntimeError(f"Refusing SSH to node '{node_id}': forbidden target IP {parsed}")
    if not allow_private_ip and parsed.is_private:
        raise RuntimeError(
            f"Refusing SSH to node '{node_id}': private IP {parsed} requires --allow-private-ip"
        )
    return str(parsed)


def validate_fleet_targets(
    discovered: Sequence[tuple[str, str]],
    *,
    requested_nodes: Sequence[str] | None = None,
    min_nodes: int = 1,
    allow_private_ip: bool = False,
) -> list[tuple[str, str]]:
    """Validate dynamically discovered fleet targets without any fixed 15-node cap."""
    if min_nodes < 1:
        raise ValueError("min_nodes must be >= 1")
    targets: list[tuple[str, str]] = []
    for nid, ip in discovered:
        clean_id = str(nid).strip()
        if not clean_id:
            continue
        safe_ip = _validate_ssh_target_ip(clean_id, ip, allow_private_ip=allow_private_ip)
        targets.append((clean_id, safe_ip))
    if requested_nodes:
        wanted = {str(n).strip() for n in requested_nodes if str(n).strip()}
        targets = [entry for entry in targets if entry[0] in wanted]
        missing = sorted(wanted - {entry[0] for entry in targets})
        if missing:
            raise RuntimeError(f"Requested provider node(s) not found or unhealthy: {', '.join(missing)}")
    if len(targets) < min_nodes:
        raise RuntimeError(
            f"Discovered {len(targets)} healthy provider node(s), below required --min-nodes={min_nodes}"
        )
    return targets


def load_nodes_file(path: Path) -> list[str]:
    nodes: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        clean = line.split("#", 1)[0].strip()
        if clean:
            nodes.append(clean)
    return nodes


def build_bundle_bytes(
    files: Iterable[str] = DEFAULT_PROVIDER_FILES,
    *,
    agent_root: Path = AGENT_ROOT,
) -> tuple[bytes, dict[str, str]]:
    """Package provider Python modules into an in-memory tar.gz bundle with SHA-256 manifest."""
    buf = io.BytesIO()
    digests: dict[str, str] = {}
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for name in files:
            src = agent_root / name
            data = src.read_bytes()
            digests[name] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
    return buf.getvalue(), digests


def _ssh_opts(args: argparse.Namespace) -> list[str]:
    opts = [
        "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "ProxyCommand=none",
        "-o", "ProxyJump=none",
    ]
    if args.identity:
        opts += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if args.batch:
        opts += ["-o", "BatchMode=yes"]
    return opts


def _run_ssh(args: argparse.Namespace, host: str, script: str) -> str:
    proc = subprocess.run(
        ["ssh", "-p", str(args.port), *_ssh_opts(args), f"{args.user}@{host}", "bash -s"],
        input=script.encode("utf-8"),
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _discover_from_control(args: argparse.Namespace, requested_nodes: list[str]) -> list[tuple[str, str]]:
    sql = build_provider_query(
        include_cn=args.include_cn,
        pool_id=args.pool or None,
        only_nodes=requested_nodes or None,
    )
    cmd = (
        f"docker exec {shlex.quote(args.pg_container)} "
        f"psql -U {shlex.quote(args.pg_user)} -d {shlex.quote(args.pg_db)} "
        f"-XqAt -v ON_ERROR_STOP=1 -c {shlex.quote(sql)}"
    )
    output = _run_ssh(args, args.control_host, cmd)
    rows: list[tuple[str, str]] = []
    for line in output.splitlines():
        if "|" in line:
            nid, ip = line.split("|", 1)
            rows.append((nid.strip(), ip.strip()))
    return rows


def _ship_one(
    args: argparse.Namespace,
    node_id: str,
    host: str,
    bundle_path: Path,
    digests: dict[str, str],
) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    remote_pkg = f"/tmp/fognas-provider-fleet-{stamp}.tar.gz"
    backup_dir = f"/var/backups/fognas-provider-fleet-{stamp}"
    manifest_lines = "\n".join(f"{sha}  {name}" for name, sha in digests.items())
    file_names = " ".join(shlex.quote(name) for name in digests.keys())

    subprocess.run(
        ["scp", "-P", str(args.port), *_ssh_opts(args), str(bundle_path), f"{args.user}@{host}:{remote_pkg}"],
        check=True,
        capture_output=True,
    )

    script = f"""set -euo pipefail
umask 077
APP=/opt/fognas-provider/app/agent
WORK="$(mktemp -d)"
PKG={shlex.quote(remote_pkg)}
BACKUP={shlex.quote(backup_dir)}
STARTED=0
cleanup() {{
  rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ] && [ "$STARTED" -eq 1 ]; then
    (cd "$BACKUP" && sha256sum -c SHA256SUMS) && cp -p "$BACKUP"/*.py "$APP/"
    systemctl restart fognas-provider.service || true
  fi
  rm -rf -- "$WORK" "$PKG"
  exit "$rc"
}}
trap cleanup EXIT
systemctl is-active fognas-provider.service fognas-provider-tls.service >/dev/null
tar -xzf "$PKG" -C "$WORK"
(cd "$WORK" && sha256sum -c <<'MANIFEST'
{manifest_lines}
MANIFEST
)
for f in {file_names}; do python3 -m py_compile "$WORK/$f"; done
if (cd "$APP" && sha256sum --quiet -c <<'MANIFEST'
{manifest_lines}
MANIFEST
); then
  echo "ALREADY_CURRENT {node_id}"
  exit 0
fi
if [ {int(args.apply)} -ne 1 ]; then
  echo "DRY_RUN_READY {node_id}"
  exit 0
fi
install -d -m 0700 "$BACKUP"
for f in {file_names}; do
  if [ -f "$APP/$f" ]; then cp -p "$APP/$f" "$BACKUP/$f"; fi
done
(cd "$BACKUP" && sha256sum *.py > SHA256SUMS)
STARTED=1
for f in {file_names}; do
  install -o root -g root -m 0644 "$WORK/$f" "$APP/$f"
done
rm -rf "$APP/__pycache__"
systemctl restart fognas-provider.service
READY=0
for _ in $(seq 1 25); do
  if curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:18180/agent/health | python3 -c 'import json,sys; assert json.load(sys.stdin).get("upload_capable")' 2>/dev/null; then
    READY=1
    break
  fi
  sleep 1
done
[ "$READY" -eq 1 ]
echo "DEPLOY_SUCCESS {node_id} backup=$BACKUP"
"""
    return _run_ssh(args, host, script)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scoped dynamic provider fleet rollout (requires --pool or --node/--nodes-file)")
    parser.add_argument("--control-host", default="154.40.36.86")
    parser.add_argument("--user", default="root")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--identity", default="")
    parser.add_argument("--batch", action="store_true")
    parser.add_argument("--pg-container", default="vpsaggregation-postgres")
    parser.add_argument("--pg-user", default="postgres")
    parser.add_argument("--pg-db", default="control_plane_finalshell")
    parser.add_argument("--pool", default="", help="Required unless --node/--nodes-file is given: storage resource_pool_id")
    parser.add_argument("--node", action="append", default=[], help="Explicit provider node_id(s) to target")
    parser.add_argument("--nodes-file", type=Path, default=None, help="File listing one explicit node_id per line")
    parser.add_argument("--include-cn", action="store_true", help="Include CN-region external transport providers")
    parser.add_argument("--allow-private-ip", action="store_true", help="Allow RFC1918 private SSH target IPs")
    parser.add_argument("--min-nodes", type=int, default=1, help="Minimum expected healthy providers (default: 1)")
    parser.add_argument("--max-workers", type=int, default=4)
    parser.add_argument("--apply", action="store_true", help="Apply updates (default is dry-run)")
    args = parser.parse_args(argv)

    requested_nodes = list(args.node or [])
    if args.nodes_file is not None:
        requested_nodes.extend(load_nodes_file(args.nodes_file))

    try:
        require_explicit_target_scope(pool_id=args.pool or None, only_nodes=requested_nodes or None)
    except ValueError as exc:
        parser.error(str(exc))

    discovered = _discover_from_control(args, requested_nodes)
    targets = validate_fleet_targets(
        discovered,
        requested_nodes=requested_nodes or None,
        min_nodes=args.min_nodes,
        allow_private_ip=args.allow_private_ip,
    )
    print(f"Discovered {len(targets)} authorized provider target(s): {', '.join(f'{nid}({ip})' for nid, ip in targets)}")

    bundle_bytes, digests = build_bundle_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        bundle_path = Path(tmp) / "fognas-provider-fleet.tar.gz"
        bundle_path.write_bytes(bundle_bytes)
        if not args.apply:
            with ThreadPoolExecutor(max_workers=max(1, args.max_workers)) as pool:
                futures = [pool.submit(_ship_one, args, nid, host, bundle_path, digests) for nid, host in targets]
                for fut in futures:
                    print(fut.result(), flush=True)
            return 0

        for nid, host in targets:
            print(_ship_one(args, nid, host, bundle_path, digests), flush=True)
            time.sleep(1.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
