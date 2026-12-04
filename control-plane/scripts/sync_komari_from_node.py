#!/usr/bin/env python3
"""Read Komari clients from a source VPS via VPSAggregation remote exec and import them."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import async_session_factory, engine, prepare_database
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeRepository
from app.services.komari_import_service import KomariImportService


KOMARI_EXPORT_COMMAND = r'''set -eu
DB="${KOMARI_DB_PATH:-/home/docker/komari/komari.db}"
if [ ! -r "$DB" ]; then
  echo "Komari database not readable: $DB" >&2
  exit 2
fi
sqlite3 -json "file:$DB?mode=ro" "
with latest as (
  select client, max(time) as last_seen from records group by client
), latest_record as (
  select r.client, r.time, r.cpu, r.ram, r.ram_total, r.disk, r.disk_total,
         r.load, r.connections, r.connections_udp
  from records r join latest l on r.client = l.client and r.time = l.last_seen
)
select
  c.uuid,
  c.name,
  c.ipv4,
  c.ipv6,
  c.region,
  c.os,
  c.kernel_version,
  c.arch,
  c.cpu_name,
  c.cpu_cores,
  c.mem_total,
  c.disk_total,
  c.version,
  c.'group' as node_group,
  c.tags,
  c.hidden,
  c.expired_at,
  l.last_seen,
  lr.cpu as last_cpu,
  lr.ram as last_ram,
  lr.ram_total as last_ram_total,
  lr.disk as last_disk,
  lr.disk_total as last_disk_total,
  lr.load as last_load,
  lr.connections,
  lr.connections_udp
from clients c
left join latest l on l.client = c.uuid
left join latest_record lr on lr.client = c.uuid
order by c.name;
"
'''


def request_json(method: str, url: str, payload: dict[str, Any] | None = None, timeout: int = 15) -> Any:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, method=method, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        body = response.read().decode("utf-8")
        return json.loads(body) if body else None


def create_remote_export_task(base_url: str, node_id: str, timeout_seconds: int) -> str:
    task = request_json(
        "POST",
        f"{base_url.rstrip('/')}/nodes/{node_id}/exec",
        {"command": KOMARI_EXPORT_COMMAND, "timeout_seconds": timeout_seconds},
    )
    return task["task_id"]


def wait_remote_task(base_url: str, task_id: str, wait_seconds: int, interval: float = 2.0) -> dict[str, Any]:
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        task = request_json("GET", f"{base_url.rstrip('/')}/nodes/exec/{task_id}")
        if task.get("status") in {"finished", "failed"}:
            return task
        time.sleep(interval)
    raise TimeoutError(f"Timed out waiting for task {task_id}")


async def import_exported_rows(rows: list[dict[str, Any]], *, source_name: str, keep_draft: bool, sync_metrics: bool) -> dict[str, Any]:
    await prepare_database()
    async with async_session_factory() as session:
        service = KomariImportService(NodeRepository(session), EventRepository(session))
        parsed_rows = [service._row_from_mapping(row) for row in rows]
        result = await service.import_rows(
            parsed_rows,
            source_name=source_name,
            keep_draft=keep_draft,
            sync_metrics=sync_metrics,
        )
        await session.commit()
    await engine.dispose()
    return result


async def run() -> int:
    parser = argparse.ArgumentParser(description="Read-only sync from a Komari source node")
    parser.add_argument("--node-id", required=True, help="VPSAggregation node id that hosts Komari")
    parser.add_argument("--base-url", default="http://127.0.0.1:34011", help="Control plane base URL")
    parser.add_argument("--source-name", default="komari-remote", help="Tag source name")
    parser.add_argument("--task-timeout", type=int, default=90, help="Remote command timeout seconds")
    parser.add_argument("--wait", type=int, default=180, help="Seconds to wait for source node heartbeat")
    parser.add_argument("--output-json", help="Optional local path to save exported rows")
    parser.add_argument("--no-keep-draft", action="store_true", help="Allow imported rows to mark nodes online")
    parser.add_argument("--no-sync-metrics", action="store_true", help="Only create/update metadata")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print result")
    args = parser.parse_args()

    task_id = create_remote_export_task(args.base_url, args.node_id, args.task_timeout)
    task = wait_remote_task(args.base_url, task_id, args.wait)
    if task.get("status") != "finished" or task.get("exit_code") != 0:
        print(json.dumps(task, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    rows = json.loads(task.get("stdout") or "[]")
    if args.output_json:
        Path(args.output_json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    result = await import_exported_rows(
        rows,
        source_name=args.source_name,
        keep_draft=not args.no_keep_draft,
        sync_metrics=not args.no_sync_metrics,
    )
    result["remote_task_id"] = task_id
    result["exported"] = len(rows)
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
