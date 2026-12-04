#!/usr/bin/env python3
"""Deploy unlimited eligible-node concurrency backend update to 154.40.36.86 (v.fogidc.com).

Replaces the 4-provider and 8-stream defaults with automatic scheduling within
eligibility, verified chunk count, and the supported transfer protocol bounds.
Uses standard OpenSSH (`ssh` / `scp`) only — zero hardcoded secrets or vault decryption.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_FILES = [
    "control-plane/app/core/config.py",
    "control-plane/app/models/transfer.py",
    "control-plane/app/services/transfer_planner.py",
    "control-plane/app/services/transfer_rate_policy.py",
    "control-plane/app/services/transfer_service.py",
    "control-plane/app/agent/consumer_downloader.py",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True)


def ssh_base(args: argparse.Namespace) -> list[str]:
    cmd = [
        "ssh", "-p", str(args.port), "-o", "ConnectTimeout=10",
        "-o", "ProxyCommand=none", "-o", "ProxyJump=none",
    ]
    if args.identity:
        cmd += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if args.batch:
        cmd += ["-o", "BatchMode=yes"]
    cmd.append(f"{args.user}@{args.host}")
    return cmd


def scp_base(args: argparse.Namespace) -> list[str]:
    cmd = [
        "scp", "-P", str(args.port), "-o", "ConnectTimeout=10",
        "-o", "ProxyCommand=none", "-o", "ProxyJump=none",
    ]
    if args.identity:
        cmd += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if args.batch:
        cmd += ["-o", "BatchMode=yes"]
    return cmd


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy unlimited eligible-node concurrency backend")
    parser.add_argument("--host", default="154.40.36.86")
    parser.add_argument("--user", default="root")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--identity", default="")
    parser.add_argument("--batch", action="store_true")
    parser.add_argument("--domain", default="v.fogidc.com")
    args = parser.parse_args()

    digests = {rel: sha256_file(REPO_ROOT / rel) for rel in BACKEND_FILES}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    remote_tmp = f"/tmp/vpsagg-unlimited-conc-{stamp}.tar.gz"
    backup_dir = f"/var/backups/vpsaggregation/pre-unlimited-conc-{stamp}"

    with tempfile.TemporaryDirectory() as td:
        tar_path = Path(td) / "backend.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            for rel in BACKEND_FILES:
                tf.add(REPO_ROOT / rel, arcname=rel)
        print(f"[1/4] Uploading {len(BACKEND_FILES)} backend modules to {args.user}@{args.host}...")
        run_cmd([*scp_base(args), str(tar_path), f"{args.user}@{args.host}:{remote_tmp}"])

    expected_json = json.dumps(digests)
    remote_script = f"""set -euo pipefail
umask 077
mkdir -p {shlex.quote(backup_dir)}
chmod 0700 {shlex.quote(backup_dir)}

echo "[2/4] Backing up existing backend files..."
tar -czf {shlex.quote(backup_dir)}/backend-backup.tar.gz -C /opt/vpsaggregation {' '.join(shlex.quote(r) for r in BACKEND_FILES)}
(cd {shlex.quote(backup_dir)} && tar -tzf backend-backup.tar.gz >/dev/null && sha256sum backend-backup.tar.gz > SHA256SUMS)
chmod 0600 {shlex.quote(backup_dir)}/*

echo "[3/4] Verifying staged modules and installing..."
STAGE="$(mktemp -d)"
install_started=0
cleanup() {{
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ] && [ "$install_started" -eq 1 ]; then
        echo 'Reverting backend files and services after failed deployment' >&2
        (cd {shlex.quote(backup_dir)} && sha256sum -c SHA256SUMS) && \
            tar -xzf {shlex.quote(backup_dir)}/backend-backup.tar.gz -C /opt/vpsaggregation && \
            systemctl restart vpsaggregation-control-plane.service vpsaggregation-worker.service || \
            echo 'Backend rollback requires manual verification' >&2
    fi
    rm -rf "$STAGE" {shlex.quote(remote_tmp)}
    exit "$rc"
}}
trap cleanup EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"

VENV_PY="/opt/vpsaggregation/control-plane/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  VENV_PY="/opt/vpsaggregation/venv/bin/python"
fi
"$VENV_PY" - "$STAGE" <<'PYEOF'
import hashlib, json, py_compile, sys
from pathlib import Path
expected = json.loads({expected_json!r})
stage = Path(sys.argv[1])
for rel, want in expected.items():
    path = stage / rel
    if hashlib.sha256(path.read_bytes()).hexdigest() != want:
        raise RuntimeError(f"SHA mismatch for {{rel}}")
    py_compile.compile(str(path), doraise=True)
print(f"Verified {{len(expected)}} backend modules (SHA-256 + py_compile OK)")
PYEOF

install_started=1
for rel in {' '.join(shlex.quote(r) for r in BACKEND_FILES)}; do
  install -m 0644 "$STAGE/$rel" "/opt/vpsaggregation/$rel.concurrency-new"
  mv -f "/opt/vpsaggregation/$rel.concurrency-new" "/opt/vpsaggregation/$rel"
  cmp -s "$STAGE/$rel" "/opt/vpsaggregation/$rel"
done

echo "[4/4] Restarting control-plane & worker..."
systemctl restart vpsaggregation-control-plane.service vpsaggregation-worker.service
for attempt in $(seq 1 15); do
    if curl -fsS --max-time 3 http://127.0.0.1:34011/ready >/dev/null; then
        break
    fi
    sleep 2
done
curl -fsS --max-time 5 http://127.0.0.1:34011/ready >/dev/null
systemctl is-active vpsaggregation-control-plane.service vpsaggregation-worker.service
echo "DEPLOY_SUCCESS backup={backup_dir}"
"""
    run_cmd([*ssh_base(args), remote_script])

    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct_opener.open(f"https://{args.domain}/health", timeout=10) as r:
        print("LIVE /health:", r.status, r.read().decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
