#!/usr/bin/env python3
"""Mark nodes whose asset audit cannot be completed through Komari exec."""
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

MANAGED_PREFIXES=("asset_audit_source=","asset_audit_status=","asset_audit_error=")

def merge_tags(existing: str | None, status: str, error: str) -> str:
    kept=[]
    for part in str(existing or '').split(';'):
        item=part.strip()
        if item and not any(item.startswith(p) for p in MANAGED_PREFIXES):
            kept.append(item)
    kept += ["asset_audit_source=komari-exec-claim", f"asset_audit_status={status}", f"asset_audit_error={error}"]
    return ' ; '.join(kept)

async def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument('--expire-seconds', type=int, default=600)
    args=parser.parse_args()
    blockers={
        'komari-7c55dbde': 'exec_runner_no_result',
        'komari-5930f332': 'exec_runner_no_result',
        'legacy-ui-synology': 'no_exec_claim_seen',
        'komari-f74fc856': 'no_heartbeat_no_exec_claim',
    }
    await prepare_database()
    async with async_session_factory() as session:
        service=RemoteExecService(RemoteExecRepository(session), NodeRepository(session))
        expired=await service.expire_stale_running_tasks(max_age_seconds=args.expire_seconds)
        repo=NodeRepository(session)
        for node_id, reason in blockers.items():
            node=await repo.get_by_node_id(node_id)
            if node:
                await repo.update_by_node_id(node_id, {'tags': merge_tags(node.tags, 'blocked', reason)})
        await session.commit()
    await engine.dispose()
    print(json.dumps({'expired_running_tasks': expired, 'marked_blocked': blockers}, ensure_ascii=False, indent=2))
    return 0
if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
