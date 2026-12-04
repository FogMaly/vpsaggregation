#!/usr/bin/env python3
"""Queue a bounded read-only audit for Linux isolated-Overlay prerequisites."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import async_session_factory, engine, prepare_database
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.remote_exec_service import RemoteExecService


OVERLAY_PREREQUISITE_AUDIT_COMMAND = r'''set -eu
python3 -I - <<'PY'
import hashlib, json, os, shlex, stat
from pathlib import Path

def file_evidence(name, maximum=134217728):
    path = Path(name)
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return {"exists": False, "path": name}
    result = {
        "exists": True,
        "gid": metadata.st_gid,
        "kind": "file" if stat.S_ISREG(metadata.st_mode) else "directory" if stat.S_ISDIR(metadata.st_mode) else "other",
        "mode": format(stat.S_IMODE(metadata.st_mode), "04o"),
        "path": name,
        "size": metadata.st_size,
        "uid": metadata.st_uid,
    }
    if stat.S_ISREG(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode) and metadata.st_size <= maximum:
        digest = hashlib.sha256()
        with open(path, "rb") as source:
            for chunk in iter(lambda: source.read(1048576), b""):
                digest.update(chunk)
        result["sha256"] = digest.hexdigest()
    return result

def control_url():
    path = Path("/etc/vpsagg/node.env")
    if not path.is_file() or path.is_symlink():
        return None
    value = None
    for raw in path.read_text(errors="replace").splitlines():
        if not raw.startswith("CONTROL_PLANE_URL="):
            continue
        parsed = shlex.split(raw.partition("=")[2], posix=True)
        if len(parsed) != 1 or value is not None:
            return "invalid"
        value = parsed[0]
    return value

processes = []
for entry in Path("/proc").iterdir():
    if not entry.name.isdigit():
        continue
    try:
        args = [part.decode("utf-8", "replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
        comm = (entry / "comm").read_text(errors="replace").strip()
    except OSError:
        continue
    if comm == "tailscaled" or any("linux-overlay-prerequisite-v" in part for part in args):
        processes.append({"args_sha256": hashlib.sha256("\0".join(args).encode()).hexdigest(), "comm": comm, "pid": int(entry.name)})

print(json.dumps({
    "control_plane_url": control_url(),
    "files": [file_evidence(name) for name in (
        "/usr/local/bin/tailscale",
        "/usr/local/bin/tailscaled",
        "/etc/sysctl.d/99-vpsaggregation-overlay.conf",
        "/var/lib/vpsaggregation-overlay-prerequisite",
        "/var/lib/vpsaggregation-overlay-prerequisite/transaction-v3.json",
        "/var/lib/tailscale/tailscaled.state",
        "/run/tailscale/tailscaled.sock",
        "/run/tailscaled.sock",
    )],
    "format": "linux-overlay-prerequisite-audit/v1",
    "ip_forward": Path("/proc/sys/net/ipv4/ip_forward").read_text("ascii").strip(),
    "processes": sorted(processes, key=lambda item: (item["comm"], item["pid"])),
}, sort_keys=True, separators=(",", ":")))
PY
'''


async def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-id", required=True)
    args = parser.parse_args()

    await prepare_database()
    async with async_session_factory() as session:
        service = RemoteExecService(
            RemoteExecRepository(session),
            NodeRepository(session),
        )
        task = await service.create_asset_audit_task(
            args.node_id,
            OVERLAY_PREREQUISITE_AUDIT_COMMAND,
            timeout_seconds=20,
            require_known_node=True,
        )
        await session.commit()
    await engine.dispose()
    if task is None:
        raise RuntimeError("node is not eligible for an Overlay prerequisite audit")
    print(json.dumps({"node_id": args.node_id, "task_id": task.task_id}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
