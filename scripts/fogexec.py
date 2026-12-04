#!/usr/bin/env python3
"""Fan one shell script out to node Agents through the control plane's remote-exec API.

Runs on the control-plane host. The admin API key is read from the control-plane
env file and never leaves the host. The script body comes from stdin.

Usage: fogexec.py --nodes a,b,c [--timeout 120] [--wait 600] < script.sh
Prints one JSON object per node: node_id, status, exit_code, stdout, stderr, error.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

ENV_FILE = "/opt/vpsaggregation/.env"
DONE = {"finished", "completed", "failed", "timeout", "expired", "cancelled", "rejected"}


def env_value(name: str) -> str:
    with open(ENV_FILE, encoding="utf-8") as handle:
        for line in handle:
            key, _, value = line.strip().partition("=")
            if key == name:
                return value.strip().strip('"').strip("'")
    raise SystemExit(f"{name} is not set in {ENV_FILE}")


def call(base: str, key: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    request.add_header("X-API-Key", key)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as response:
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return {"http_error": exc.code, "detail": exc.read().decode(errors="replace")[:500]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--nodes", required=True)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--wait", type=int, default=600)
    args = parser.parse_args()
    script = sys.stdin.read()
    if not script.strip() or len(script.encode()) > 4000:
        raise SystemExit("script must be 1..4000 bytes")
    key = next(k.strip() for k in env_value("CP_API_API_KEYS").split(",") if k.strip())
    base = f"http://127.0.0.1:{env_value('CP_API_PORT')}/api"

    tasks: dict[str, str] = {}
    for node in [n.strip() for n in args.nodes.split(",") if n.strip()]:
        created = call(base, key, "POST", f"/nodes/{node}/exec",
                       {"command": script, "timeout_seconds": args.timeout})
        if created.get("task_id"):
            tasks[node] = created["task_id"]
        else:
            print(json.dumps({"node_id": node, "status": "not_created", "error": created}), flush=True)

    deadline = time.monotonic() + args.wait
    while tasks and time.monotonic() < deadline:
        time.sleep(3)
        for node, task_id in list(tasks.items()):
            task = call(base, key, "GET", f"/nodes/exec/{task_id}")
            if task.get("status") in DONE:
                print(json.dumps({field: task.get(field) for field in
                                  ("node_id", "task_id", "status", "exit_code", "stdout", "stderr", "error")},
                                 ensure_ascii=False), flush=True)
                del tasks[node]
    for node, task_id in tasks.items():
        print(json.dumps({"node_id": node, "task_id": task_id, "status": "wait_timeout"}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
