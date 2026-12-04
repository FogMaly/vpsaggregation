#!/usr/bin/env python3
"""Queue fixed read-only asset audit tasks for nodes that already poll /exec/claim."""
from __future__ import annotations

import argparse
import asyncio
import uuid
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import async_session_factory, engine, prepare_database
from app.models.remote_exec import RemoteExecCreate
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.remote_exec_service import RemoteExecService

ASSET_AUDIT_COMMAND = r'''set -eu
python3 - <<'PY'
import json
import os
import platform
import signal
import socket
import subprocess
from datetime import datetime, timezone

def run(cmd, timeout=8):
    process = None
    try:
        process = subprocess.Popen(
            cmd,
            shell=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        stdout, stderr = process.communicate(timeout=timeout)
        return {"exit_code": process.returncode, "stdout": stdout[-8000:], "stderr": stderr[-4000:]}
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = process.communicate()
        return {"exit_code": 124, "stdout": stdout[-8000:], "stderr": stderr[-4000:], "timed_out": True}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}

def redact(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in ("password", "passwd", "token", "secret", "key", "cookie", "authorization")):
                out[str(key)] = "***REDACTED***"
            else:
                out[str(key)] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value[:500]]
    if isinstance(value, str):
        return value[:12000]
    return value

payload = {
    "source": "komari-exec-claim",
    "reported_at": datetime.now(timezone.utc).isoformat(),
    "summary": {"hostname": socket.gethostname(), "platform": platform.platform()},
    "ports": run("ss -lnt 2>/dev/null | sed -n '1,160p'", timeout=3),
    "services": run("systemctl --type=service --state=running --no-pager --plain 2>/dev/null | sed -n '1,120p'", timeout=4),
    "vpsaggregation": {
        "service_status": run("systemctl status vpsaggregation-data-plane.service vpsaggregation-provider.service vpsaggregation-consumer.service --no-pager 2>&1 | tail -120", timeout=5),
        "upgrade_journal": run("journalctl --since '30 minutes ago' --no-pager 2>&1 | grep -E 'vpsagg-agent-upgrade|vpsaggregation-data|VPSAGG|managed enrollment|data plane' | tail -200", timeout=7),
        "latest_upgrade_failure": run("latest=$(systemctl --failed --no-legend --plain 2>/dev/null | awk '$1 ~ /^vpsagg-agent-upgrade-[0-9]+(-[0-9]+)?\\.service$/ {print $1}' | sort -V | tail -1); if [ -n \"$latest\" ]; then printf 'unit=%s\\n' \"$latest\"; systemctl status \"$latest\" --no-pager -l 2>&1; journalctl -u \"$latest\" --no-pager -n 240 2>&1; else printf 'unit=none\\n'; fi", timeout=10),
        "failed_units": run("systemctl --failed --no-pager --plain 2>&1 | tail -80", timeout=4),
        "service_user": run("id vpsaggregation-data 2>&1 || true", timeout=3),
        "installed_files": run("for d in /usr/local/lib/vpsaggregation-data-plane /etc/vpsaggregation-data-plane /srv/vpsaggregation; do [ -e \"$d\" ] && find \"$d\" -maxdepth 4 -printf '%y %m %u:%g %p\\n' 2>/dev/null; done | sort | tail -220", timeout=6),
        "safe_config": run("python3 - <<'PY2'\nimport hashlib, json, shlex\nfrom pathlib import Path\nresult = {}\nfor name, path in [('agent', Path('/etc/vpsagg/node.env')), ('data_plane', Path('/etc/vpsagg/data-plane.env'))]:\n    item = {'exists': path.is_file()}\n    if path.is_file():\n        values = {}\n        for raw in path.read_text(errors='replace').splitlines():\n            if not raw or raw.lstrip().startswith('#') or '=' not in raw:\n                continue\n            key, value = raw.split('=', 1)\n            try:\n                parsed = shlex.split(value, posix=True)\n                values[key] = parsed[0] if len(parsed) == 1 else value\n            except ValueError:\n                values[key] = value\n        token = values.get('NODE_TOKEN') or values.get('VPSAGG_NODE_TOKEN') or ''\n        item['token_sha256'] = hashlib.sha256(token.encode()).hexdigest() if token else None\n        for key in ('NODE_ID', 'VPSAGG_NODE_ID', 'CONTROL_PLANE_URL', 'ENDPOINT', 'VPSAGG_CONTROL_URL', 'VPSAGG_DATA_PLANE_MODES', 'VPSAGG_RELEASE_SHA256'):\n            if key in values:\n                item[key] = values[key]\n    result[name] = item\nstatus = Path('/var/lib/vpsaggregation-agent/data-plane/data-plane-status.json')\nresult['status'] = json.loads(status.read_text()) if status.is_file() else None\nprint(json.dumps(result, sort_keys=True))\nPY2", timeout=5),
        "overlay_prerequisites": {
            "executables": run("for c in tailscale tailscaled curl getent ip iptables iptables-save sysctl systemctl systemd-run nsenter python3; do p=$(command -v \"$c\" 2>/dev/null || true); if [ -n \"$p\" ]; then printf '%s=%s\\n' \"$c\" \"$p\"; else printf '%s=missing\\n' \"$c\"; fi; done", timeout=4),
            "kernel": run("printf 'ip_forward='; sysctl -n net.ipv4.ip_forward 2>/dev/null || true; printf 'src_valid_mark='; sysctl -n net.ipv4.conf.all.src_valid_mark 2>/dev/null || true; printf 'pid1='; ps -p 1 -o comm= 2>/dev/null || true; printf 'netns='; readlink /proc/1/ns/net 2>/dev/null || true; stat -c 'tun=%F:%a:%u:%g' /dev/net/tun 2>/dev/null || printf 'tun=missing\\n'; systemd --version 2>/dev/null | head -1", timeout=4),
            "resolver": run("for p in /run/systemd/resolve/resolv.conf /run/NetworkManager/no-stub-resolv.conf /run/NetworkManager/resolv.conf /etc/resolv.conf; do if [ -f \"$p\" ] && [ ! -L \"$p\" ]; then printf '%s:' \"$p\"; sed -n 's/^[[:space:]]*nameserver[[:space:]]\\+//p' \"$p\" | paste -sd, -; fi; done", timeout=4),
            "managed_state": run("for p in /usr/local/bin/tailscale /usr/local/bin/tailscaled /etc/sysctl.d/99-vpsaggregation-overlay.conf /var/lib/vpsaggregation-overlay-prerequisite /var/lib/vpsaggregation-overlay-prerequisite/transaction-v3.json /var/lib/vpsaggregation-overlay /run/vpsaggregation-overlay /var/lib/tailscale/tailscaled.state /run/tailscale/tailscaled.sock /run/tailscaled.sock; do if [ -e \"$p\" ] || [ -L \"$p\" ]; then stat -c '%F:%a:%u:%g:%s:%n' \"$p\"; if [ -f \"$p\" ] && [ ! -L \"$p\" ] && [ \"$(stat -c %s \"$p\")\" -le 134217728 ]; then sha256sum \"$p\"; fi; fi; done; if [ -f /etc/sysctl.d/99-vpsaggregation-overlay.conf ] && [ ! -L /etc/sysctl.d/99-vpsaggregation-overlay.conf ]; then sed -n '1,4p' /etc/sysctl.d/99-vpsaggregation-overlay.conf; fi; ps -eo pid=,comm=,args= 2>/dev/null | awk '$2 == \"tailscaled\" || $0 ~ /linux-overlay-prerequisite-v[123]/ {print}' | sed -n '1,80p'; ip netns list 2>/dev/null | sed -n '/^vpsagg-overlay\\b/p'", timeout=6),
            "latest_provisioning": run("latest=$(timeout 5s systemctl list-units --all --no-legend --plain 'vpsagg-overlay-prerequisite-*.service' 2>/dev/null | awk '{print $1}' | sort -V | tail -1); if [ -n \"$latest\" ]; then printf 'unit=%s\\n' \"$latest\"; timeout 5s systemctl status \"$latest\" --no-pager -l 2>&1 || true; timeout 5s journalctl -u \"$latest\" --no-pager -n 120 2>&1 || true; else printf 'unit=none\\n'; fi", timeout=12),
        },
    },
    "projects": run("for d in /opt /srv /var/www /home/web; do [ -d \"$d\" ] && find \"$d\" -maxdepth 2 -mindepth 1 -type d 2>/dev/null; done | sort | sed -n '1,180p'", timeout=4),
    "domains": run("for d in /etc/nginx /home/web/conf.d /etc/caddy /etc/traefik; do [ -d \"$d\" ] && find \"$d\" -maxdepth 2 -type f 2>/dev/null; done | sort | sed -n '1,120p'", timeout=4),
    "logs": {"recent_warnings": run("journalctl -p warning..alert --since '2 hours ago' --no-pager 2>/dev/null | tail -80", timeout=5)},
    "raw": {
        "ip_addr": run("ip -brief addr 2>/dev/null", timeout=3),
        "routes": run("ip route 2>/dev/null", timeout=3),
        "docker": run("command -v docker >/dev/null 2>&1 && docker ps --format 'table {{.Names}}\\t{{.Image}}\\t{{.Ports}}\\t{{.Status}}' || true", timeout=4),
        "tailscale": run("command -v tailscale >/dev/null 2>&1 && tailscale status --json || true", timeout=4),
        "disk": run("df -hT", timeout=4),
    },
    "risks": [],
}
print(json.dumps(redact(payload), ensure_ascii=False))
PY
'''

async def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-id", action="append", help="Queue one node id; repeatable. Defaults to every known node.")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    await prepare_database()
    queued = []
    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        task_repo = RemoteExecRepository(session)
        service = RemoteExecService(task_repo, node_repo)
        if args.node_id:
            nodes = [await node_repo.get_by_node_id(node_id) for node_id in args.node_id]
            nodes = [node for node in nodes if node is not None]
        else:
            nodes = await node_repo.list(limit=args.limit or 1000, order_by="created_at", desc=True)
        for node in nodes[: args.limit or None]:
            task = await service.create_asset_audit_task(node.node_id, ASSET_AUDIT_COMMAND, timeout_seconds=90)
            if task:
                queued.append(task.task_id)
        await session.commit()
    await engine.dispose()
    print({"queued": len(queued), "task_ids": queued})
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
