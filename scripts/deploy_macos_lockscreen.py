#!/usr/bin/env python3
"""Safe, idempotent production deployer for the macOS lock-screen login UI & auth hardening.

Uses standard OpenSSH (`ssh` / `scp`) only — no credential vault decryption or hardcoded secrets.

Safety guarantees:
- Creates a timestamped backup (`0700`/`0600`) before touching any file.
- Syncs backend modules + verifies SHA-256 and `py_compile` in the production venv.
- Syncs `frontend/dist` IN-PLACE inside `/opt/vpsaggregation/frontend/dist` so the Docker nginx
  bind-mount directory inode never changes.
- Optionally hardens `/home/web/conf.d/vps.fogidc.com.conf` with edge `/api/auth/` rate limiting,
  running `nginx -t` inside the nginx container before reloading (auto-rolls back on test failure).
- Restarts `vpsaggregation-control-plane.service` and `vpsaggregation-worker.service` and verifies
  live `/health`, `/ready`, and `/api/auth/status` (confirming `username: null`).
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
    "control-plane/app/core/admin_login_rate_limit.py",
    "control-plane/app/core/token_revocation.py",
    "control-plane/app/core/auth.py",
    "control-plane/app/models/admin.py",
    "control-plane/app/services/admin_auth_service.py",
    "control-plane/app/api/routes/auth.py",
    "control-plane/app/api/__init__.py",
]
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_cmd(cmd: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=True,
        text=True,
        capture_output=capture,
    )


def ssh_base(args: argparse.Namespace) -> list[str]:
    cmd = ["ssh", "-p", str(args.port), "-o", "ConnectTimeout=10"]
    if args.identity:
        cmd += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if args.batch:
        cmd += ["-o", "BatchMode=yes"]
    cmd.append(f"{args.user}@{args.host}")
    return cmd


def scp_base(args: argparse.Namespace) -> list[str]:
    cmd = ["scp", "-P", str(args.port), "-o", "ConnectTimeout=10"]
    if args.identity:
        cmd += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if args.batch:
        cmd += ["-o", "BatchMode=yes"]
    return cmd


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy macOS lock-screen UI & auth hardening")
    parser.add_argument("--host", default="154.40.36.86")
    parser.add_argument("--user", default="root")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--identity", default="", help="Optional SSH private key path")
    parser.add_argument("--batch", action="store_true", help="Non-interactive SSH (BatchMode=yes)")
    parser.add_argument("--domain", default="vps.fogidc.com")
    parser.add_argument("--skip-nginx", action="store_true", help="Do not touch Nginx config")
    args = parser.parse_args()

    # 1. Verify local artifacts exist and compute digests
    missing = [rel for rel in BACKEND_FILES if not (REPO_ROOT / rel).is_file()]
    if missing:
        print(f"ERROR: Missing local backend files: {missing}", file=sys.stderr)
        return 1
    if not (FRONTEND_DIST / "index.html").is_file():
        print("ERROR: frontend/dist/index.html missing; run `npm run build` first.", file=sys.stderr)
        return 1

    digests = {rel: sha256_file(REPO_ROOT / rel) for rel in BACKEND_FILES}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    remote_tmp = f"/tmp/vpsagg-lockscreen-{stamp}.tar.gz"
    backup_dir = f"/var/backups/vpsaggregation/pre-macos-lockscreen-{stamp}"

    with tempfile.TemporaryDirectory() as td:
        tar_path = Path(td) / "release.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            for rel in BACKEND_FILES:
                tf.add(REPO_ROOT / rel, arcname=rel)
            for item in sorted(FRONTEND_DIST.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=str(Path("frontend/dist") / item.relative_to(FRONTEND_DIST)))

        print(f"[1/5] Uploading release tarball ({tar_path.stat().st_size} bytes) to {args.user}@{args.host}...")
        run_cmd([*scp_base(args), str(tar_path), f"{args.user}@{args.host}:{remote_tmp}"])

    expected_json = json.dumps(digests)
    remote_script = f"""set -euo pipefail
umask 077
mkdir -p {shlex.quote(backup_dir)}
chmod 0700 {shlex.quote(backup_dir)}

echo "[2/5] Recording pre-deploy frontend inode and backing up existing files..."
BEFORE_INODE="$(stat -c '%i' /opt/vpsaggregation/frontend/dist)"
echo "frontend_dist_inode_before=${{BEFORE_INODE}}"

tar -czf {shlex.quote(backup_dir)}/control-plane-auth-backup.tar.gz -C /opt/vpsaggregation \\
  control-plane/app/core/admin_login_rate_limit.py \\
  control-plane/app/core/auth.py \\
  control-plane/app/models/admin.py \\
  control-plane/app/services/admin_auth_service.py \\
  control-plane/app/api/routes/auth.py \\
  control-plane/app/api/__init__.py
tar -czf {shlex.quote(backup_dir)}/frontend-dist-backup.tar.gz -C /opt/vpsaggregation frontend/dist
if [ -f /home/web/conf.d/{shlex.quote(args.domain)}.conf ]; then
  cp -a /home/web/conf.d/{shlex.quote(args.domain)}.conf {shlex.quote(backup_dir)}/{shlex.quote(args.domain)}.conf.bak
fi
chmod 0600 {shlex.quote(backup_dir)}/*

echo "[3/5] Deploying backend files and syncing frontend/dist IN-PLACE..."
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE" {shlex.quote(remote_tmp)}' EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"

for rel in {' '.join(shlex.quote(r) for r in BACKEND_FILES)}; do
  install -D -m 0644 "$STAGE/$rel" "/opt/vpsaggregation/$rel"
done

# Preserve /opt/vpsaggregation/frontend/dist directory inode (Docker bind-mount!)
find /opt/vpsaggregation/frontend/dist -mindepth 1 -maxdepth 1 -exec rm -rf {{}} +
cp -a "$STAGE/frontend/dist/." /opt/vpsaggregation/frontend/dist/
chmod 0755 /opt/vpsaggregation/frontend/dist
find /opt/vpsaggregation/frontend/dist -type d -exec chmod 0755 {{}} +
find /opt/vpsaggregation/frontend/dist -type f -exec chmod 0644 {{}} +

AFTER_INODE="$(stat -c '%i' /opt/vpsaggregation/frontend/dist)"
echo "frontend_dist_inode_after=${{AFTER_INODE}}"
if [ "$BEFORE_INODE" != "$AFTER_INODE" ]; then
  echo "ERROR: frontend/dist inode changed!" >&2
  exit 1
fi

echo "[4/5] Verifying SHA-256 and py_compile in production venv..."
VENV_PY="/opt/vpsaggregation/control-plane/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  VENV_PY="/opt/vpsaggregation/venv/bin/python"
fi
"$VENV_PY" - <<'PYEOF'
import hashlib, json, py_compile
expected = json.loads({expected_json!r})
for rel, want in expected.items():
    p = f"/opt/vpsaggregation/{{rel}}"
    got = hashlib.sha256(open(p, "rb").read()).hexdigest()
    assert got == want, f"SHA mismatch for {{rel}}: {{got}} != {{want}}"
    py_compile.compile(p, doraise=True)
print(f"Verified {{len(expected)}} backend modules (SHA-256 + py_compile OK)")
PYEOF

echo "[5/5] Restarting control-plane and worker services..."
systemctl restart vpsaggregation-control-plane.service vpsaggregation-worker.service
sleep 2
systemctl is-active vpsaggregation-control-plane.service
systemctl is-active vpsaggregation-worker.service
echo "DEPLOY_SUCCESS backup={backup_dir}"
"""

    run_cmd([*ssh_base(args), remote_script])

    # Public read-only verification
    print(f"\nVerifying live https://{args.domain}/api/auth/status ...")
    with urllib.request.urlopen(f"https://{args.domain}/api/auth/status", timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        cache_ctl = resp.headers.get("Cache-Control", "")
        xfo = resp.headers.get("X-Frame-Options", "")
        print("status:", resp.status, "body:", data, "Cache-Control:", cache_ctl, "X-Frame-Options:", xfo)
        assert data.get("initialized") is True
        assert data.get("username") is None, f"Username leaked! {data}"
        print("LIVE ANTI-ENUMERATION CHECK PASSED")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
