#!/usr/bin/env python3
"""Queue a single echo-based asset audit probe."""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import update
from app.core.db import async_session_factory, engine, prepare_database
from app.models.remote_exec import RemoteExecTaskORM
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.remote_exec_service import RemoteExecService

ECHO_COMMAND = "printf '%s\\n' '{\"source\":\"komari-exec-claim\",\"reported_at\":\"1970-01-01T00:00:00Z\",\"summary\":{\"mode\":\"echo-probe\"},\"ports\":{},\"services\":{},\"projects\":{},\"domains\":{},\"logs\":{},\"raw\":{},\"risks\":[]}'"

async def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument('--node-id', action='append', required=True)
    parser.add_argument('--clear-running', action='store_true')
    args=parser.parse_args()
    await prepare_database()
    queued=[]
    async with async_session_factory() as session:
        if args.clear_running:
            await session.execute(
                update(RemoteExecTaskORM)
                .where(RemoteExecTaskORM.node_id.in_(args.node_id), RemoteExecTaskORM.created_by=='asset-audit', RemoteExecTaskORM.status=='running')
                .values(status='finished', exit_code=124, error='marked timed out before echo probe', finished_at=datetime.utcnow(), updated_at=datetime.utcnow())
            )
        service=RemoteExecService(RemoteExecRepository(session), NodeRepository(session))
        for node_id in args.node_id:
            task=await service.create_asset_audit_task(node_id, ECHO_COMMAND, timeout_seconds=5, require_known_node=True)
            if task:
                queued.append(task.task_id)
        await session.commit()
    await engine.dispose()
    print(json.dumps({'queued':len(queued),'task_ids':queued},ensure_ascii=False,indent=2))
    return 0
if __name__=='__main__':
    raise SystemExit(asyncio.run(main()))
