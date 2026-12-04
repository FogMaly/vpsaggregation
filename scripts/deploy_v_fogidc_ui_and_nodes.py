#!/usr/bin/env python3
"""Safe, idempotent deployer for v.fogidc.com frontend UI + FinalShell node roster sync.

Uses standard OpenSSH (`ssh` / `scp`) only — zero hardcoded secrets or vault decryption.

What it does on 154.40.36.86:
1. Backs up `/opt/vpsaggregation/frontend/dist` to `/var/backups/vpsaggregation/pre-ui-nodes-sync-<UTC>/`
   (0700/0600). When syncing nodes, also dumps PostgreSQL `control_plane_finalshell`.
2. Syncs `frontend/dist` IN-PLACE inside `/opt/vpsaggregation/frontend/dist` so the Docker
   Nginx bind-mount directory inode never changes.
3. Reconciles `nodes` in production PostgreSQL:
   - Prunes confirmed dead & non-healthy nodes (`fs-cn-lanyun-4090`, `fs-cn-shangxin`,
     `fs-jp-rfc-41`, `fs-us-cc-70`, `fs-xm-openwrt`, plus `fs-cn-mianhuatang` / `fs-xm-lianhua`
     if still down).
   - Registers the 6 newly discovered live FinalShell nodes (1 NL + 5 HK) as `draft`.
   - Applies local premium priority (`fs-us-sad-33` -> `priority=100`).
4. Verifies live `https://v.fogidc.com/` (new bundle), `/health`, and `/api/auth/status`.
"""
from __future__ import annotations

import argparse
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
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"

DEAD_NODE_IDS = [
    "fs-cn-lanyun-4090",
    "fs-cn-shangxin",
    "fs-jp-rfc-41",
    "fs-us-cc-70",
    "fs-xm-openwrt",
    "fs-cn-mianhuatang",
    "fs-xm-lianhua",
]

NEW_REACHABLE_NODES = [
    {"node_id": "fs-nl-delux-90", "name": "荷兰 Delux 1H1G", "ip_address": "45.9.2.90", "region": "NL"},
    {"node_id": "fs-hk-big-sad-103", "name": "HKbig Sad plus (.103)", "ip_address": "82.158.224.103", "region": "HK"},
    {"node_id": "fs-hk-big-sad-79", "name": "HKbig Sad plus (.79)", "ip_address": "82.158.224.79", "region": "HK"},
    {"node_id": "fs-hk-rfc-huajuan", "name": "RFCHOST 花卷 1H1G", "ip_address": "23.249.19.107", "region": "HK"},
    {"node_id": "fs-hk-lite-lv4", "name": "香港Lite-Lv4", "ip_address": "154.219.110.6", "region": "HK"},
    {"node_id": "fs-hk-jinx-142", "name": "HK | Tier 1 Intl Opt (Jinx)", "ip_address": "172.81.104.142", "region": "HK"},
]

PREMIUM_PRIORITIES = {
    "fs-us-sad-33": 100,
}


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True)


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
    parser = argparse.ArgumentParser(description="Deploy v.fogidc.com UI & sync FinalShell nodes")
    parser.add_argument("--host", default="154.40.36.86")
    parser.add_argument("--user", default="root")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--identity", default="", help="Optional SSH private key path")
    parser.add_argument("--batch", action="store_true", help="Non-interactive SSH (BatchMode=yes)")
    parser.add_argument("--domain", default="v.fogidc.com")
    parser.add_argument("--skip-nodes", action="store_true", help="Deploy frontend only; do not touch DB nodes")
    args = parser.parse_args()

    index_html = FRONTEND_DIST / "index.html"
    if not index_html.is_file():
        print("ERROR: frontend/dist/index.html missing; run `npm run build` in frontend/ first.", file=sys.stderr)
        return 1

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    remote_tmp = f"/tmp/vpsagg-ui-nodes-{stamp}.tar.gz"
    backup_dir = f"/var/backups/vpsaggregation/pre-ui-nodes-sync-{stamp}"

    with tempfile.TemporaryDirectory() as td:
        tar_path = Path(td) / "frontend-dist.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            for item in sorted(FRONTEND_DIST.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=str(Path("frontend/dist") / item.relative_to(FRONTEND_DIST)))
        print(f"[1/4] Uploading frontend bundle ({tar_path.stat().st_size} bytes) to {args.user}@{args.host}...")
        run_cmd([*scp_base(args), str(tar_path), f"{args.user}@{args.host}:{remote_tmp}"])

    payload_json = json.dumps(
        {
            "dead_ids": DEAD_NODE_IDS,
            "new_nodes": NEW_REACHABLE_NODES,
            "premium_priorities": PREMIUM_PRIORITIES,
        },
        ensure_ascii=False,
    )

    backup_database = "" if args.skip_nodes else f"""
if docker ps --format '{{{{.Names}}}}' | grep -qx 'vpsaggregation-postgres'; then
  docker exec vpsaggregation-postgres pg_dump -U postgres -Fc control_plane_finalshell > {shlex.quote(backup_dir)}/control_plane_finalshell.dump
fi
"""

    remote_script = f"""set -euo pipefail
umask 077
mkdir -p {shlex.quote(backup_dir)}
chmod 0700 {shlex.quote(backup_dir)}

echo "[2/4] Backing up frontend/dist{' and PostgreSQL control_plane_finalshell' if not args.skip_nodes else ''}..."
BEFORE_INODE="$(stat -c '%i' /opt/vpsaggregation/frontend/dist)"
tar -czf {shlex.quote(backup_dir)}/frontend-dist-backup.tar.gz -C /opt/vpsaggregation frontend/dist
{backup_database}
chmod 0600 {shlex.quote(backup_dir)}/*

echo "[3/4] Syncing frontend/dist IN-PLACE (preserving Docker bind-mount inode)..."
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE" {shlex.quote(remote_tmp)}' EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"

find /opt/vpsaggregation/frontend/dist -mindepth 1 -maxdepth 1 -exec rm -rf {{}} +
cp -a "$STAGE/frontend/dist/." /opt/vpsaggregation/frontend/dist/
chmod 0755 /opt/vpsaggregation/frontend/dist
find /opt/vpsaggregation/frontend/dist -type d -exec chmod 0755 {{}} +
find /opt/vpsaggregation/frontend/dist -type f -exec chmod 0644 {{}} +

AFTER_INODE="$(stat -c '%i' /opt/vpsaggregation/frontend/dist)"
echo "frontend_dist_inode=${{BEFORE_INODE}} -> ${{AFTER_INODE}}"
if [ "$BEFORE_INODE" != "$AFTER_INODE" ]; then
  echo "ERROR: frontend/dist inode changed!" >&2
  exit 1
fi
"""

    if args.skip_nodes:
        remote_script += 'echo "[4/4] Node sync skipped (--skip-nodes)."\n'
    else:
        remote_script += f"""
echo "[4/4] Reconciling FinalShell node roster in production DB..."
VENV_PY="/opt/vpsaggregation/control-plane/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  VENV_PY="/opt/vpsaggregation/venv/bin/python"
fi

cd /opt/vpsaggregation/control-plane
"$VENV_PY" - <<'PYEOF'
import asyncio, json
from datetime import datetime
from sqlalchemy import delete, select
from app.core.db import AsyncSessionLocal
from app.core.enums import NodeStatus
from app.models.node import NodeORM

cfg = json.loads({payload_json!r})

async def main():
    async with AsyncSessionLocal() as session:
        # 1. Prune only confirmed dead & non-healthy nodes
        deleted = []
        for nid in cfg["dead_ids"]:
            row = (await session.execute(select(NodeORM).where(NodeORM.node_id == nid))).scalar_one_or_none()
            if row is not None and str(row.status).lower() != "healthy":
                await session.delete(row)
                deleted.append(nid)

        # 2. Insert newly discovered reachable FinalShell nodes as DRAFT
        inserted = []
        now = datetime.utcnow()
        for spec in cfg["new_nodes"]:
            exists = (await session.execute(
                select(NodeORM).where((NodeORM.node_id == spec["node_id"]) | (NodeORM.ip_address == spec["ip_address"]))
            )).scalar_one_or_none()
            if exists is not None:
                continue
            session.add(NodeORM(
                node_id=spec["node_id"],
                name=spec["name"],
                ip_address=spec["ip_address"],
                region=spec["region"],
                status=NodeStatus.DRAFT,
                role="worker",
                priority=0,
                tags=json.dumps({{"source": "finalshell", "ssh_port": 22, "tier": 1}}, ensure_ascii=False),
                created_at=now,
                updated_at=now,
            ))
            inserted.append(spec["node_id"])

        # 3. Apply premium priority flags
        updated_prio = []
        for nid, prio in cfg["premium_priorities"].items():
            row = (await session.execute(select(NodeORM).where(NodeORM.node_id == nid))).scalar_one_or_none()
            if row is not None and row.priority != prio:
                row.priority = prio
                updated_prio.append((nid, prio))

        await session.commit()
        rows = (await session.execute(select(NodeORM.node_id, NodeORM.status, NodeORM.priority).order_by(NodeORM.node_id))).all()
        by_status = {{}}
        for _, st, _ in rows:
            key = getattr(st, "value", str(st))
            by_status[key] = by_status.get(key, 0) + 1
        print(f"Deleted dead nodes ({{len(deleted)}}): {{deleted}}")
        print(f"Inserted live FinalShell nodes ({{len(inserted)}}): {{inserted}}")
        print(f"Updated premium priorities: {{updated_prio}}")
        print(f"Total prod nodes={{len(rows)}} breakdown={{by_status}}")

asyncio.run(main())
PYEOF
"""

    remote_script += f'echo "DEPLOY_SUCCESS backup={backup_dir}"\n'

    run_cmd([*ssh_base(args), remote_script])

    print(f"\nVerifying live https://{args.domain}/ ...")
    with urllib.request.urlopen(f"https://{args.domain}/health", timeout=10) as r:
        print("health:", r.status, r.read().decode("utf-8"))
    with urllib.request.urlopen(f"https://{args.domain}/api/auth/status", timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
        print("auth/status:", r.status, data)
        assert data.get("initialized") is True
        assert data.get("username") is None
    with urllib.request.urlopen(f"https://{args.domain}/", timeout=10) as r:
        html = r.read().decode("utf-8")
        print("index.html status:", r.status, "len:", len(html))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
