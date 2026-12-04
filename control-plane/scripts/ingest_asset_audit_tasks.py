#!/usr/bin/env python3
"""Ingest finished asset-audit remote exec task stdout into node asset audit storage."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import async_session_factory, engine, prepare_database
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.komari_asset_audit_service import KomariAssetAuditService

async def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", action="append")
    parser.add_argument("--node-id", action="append")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument(
        "--alias-map",
        default="/root/workspace/inventory/komari-agent-alias-map.json",
        help="JSON mapping from agent path node_id to canonical database node_id",
    )
    args = parser.parse_args()
    alias_map: dict[str, str] = {}
    alias_path = Path(args.alias_map)
    if alias_path.exists():
        alias_map = json.loads(alias_path.read_text(encoding="utf-8"))

    await prepare_database()
    ingested: list[str] = []
    skipped: list[dict[str, Any]] = []
    async with async_session_factory() as session:
        remote_repo = RemoteExecRepository(session)
        node_repo = NodeRepository(session)
        service = KomariAssetAuditService(node_repo, NodeMetricSampleRepository(session), EventRepository(session))
        tasks = []
        if args.task_id:
            for task_id in args.task_id:
                task = await remote_repo.get_by_task_id(task_id)
                if task:
                    tasks.append(task)
        else:
            nodes = []
            if args.node_id:
                nodes = [node for node_id in args.node_id if (node := await node_repo.get_by_node_id(node_id))]
            else:
                nodes = await node_repo.list(limit=1000, order_by="created_at", desc=True)
            query_node_ids = [node.node_id for node in nodes] + list(alias_map.keys())
            for query_node_id in query_node_ids:
                for task in await remote_repo.list_for_node(query_node_id, limit=args.limit):
                    if task.created_by == "asset-audit" and task.status == "finished":
                        tasks.append(task)
        seen = set()
        for task in tasks:
            if task.task_id in seen:
                continue
            seen.add(task.task_id)
            if task.created_by != "asset-audit":
                skipped.append({"task_id": task.task_id, "reason": "not_asset_audit"})
                continue
            if task.exit_code != 0:
                skipped.append({"task_id": task.task_id, "node_id": task.node_id, "reason": f"exit_{task.exit_code}"})
                continue
            try:
                payload = json.loads(task.stdout or "{}")
            except json.JSONDecodeError as exc:
                skipped.append({"task_id": task.task_id, "node_id": task.node_id, "reason": f"invalid_json:{exc}"})
                continue
            if not isinstance(payload, dict) or payload.get("source") != "komari-exec-claim":
                skipped.append({"task_id": task.task_id, "node_id": task.node_id, "reason": "not_asset_audit_payload"})
                continue
            canonical_node_id = alias_map.get(task.node_id, task.node_id)
            await service.ingest(canonical_node_id, payload)
            ingested.append(task.task_id)
        await session.commit()
    await engine.dispose()
    print(json.dumps({"ingested": len(ingested), "task_ids": ingested, "skipped": skipped}, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
