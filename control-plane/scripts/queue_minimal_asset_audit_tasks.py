#!/usr/bin/env python3
"""Queue a minimal asset audit task for nodes whose richer audit command hangs."""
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

MINIMAL_COMMAND = r'''set -eu
python3 - <<'PY'
import json, platform, socket
from datetime import datetime, timezone
print(json.dumps({
  "source": "komari-exec-claim",
  "reported_at": datetime.now(timezone.utc).isoformat(),
  "summary": {"hostname": socket.gethostname(), "platform": platform.platform(), "mode": "minimal"},
  "ports": {},
  "services": {},
  "projects": {},
  "domains": {},
  "logs": {},
  "raw": {},
  "risks": [{"severity":"info","message":"minimal audit used because richer audit command timed out"}]
}, ensure_ascii=False))
PY
'''

async def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument('--node-id', action='append', required=True)
    parser.add_argument('--mark-running-timeout', action='store_true')
    args=parser.parse_args()
    await prepare_database()
    queued=[]
    async with async_session_factory() as session:
        node_repo=NodeRepository(session)
        remote_repo=RemoteExecRepository(session)
        if args.mark_running_timeout:
            from sqlalchemy import update
            from datetime import datetime
            from app.models.remote_exec import RemoteExecTaskORM
            await session.execute(
                update(RemoteExecTaskORM)
                .where(
                    RemoteExecTaskORM.node_id.in_(args.node_id),
                    RemoteExecTaskORM.created_by == 'asset-audit',
                    RemoteExecTaskORM.status == 'running',
                )
                .values(status='finished', exit_code=124, error='marked timed out before minimal retry', finished_at=datetime.utcnow(), updated_at=datetime.utcnow())
            )
        service=RemoteExecService(remote_repo,node_repo)
        for node_id in args.node_id:
            task=await service.create_asset_audit_task(node_id, MINIMAL_COMMAND, timeout_seconds=20, require_known_node=True)
            if task:
                queued.append(task.task_id)
        await session.commit()
    await engine.dispose()
    print(json.dumps({'queued':len(queued),'task_ids':queued},ensure_ascii=False,indent=2))
    return 0
if __name__=='__main__':
    raise SystemExit(asyncio.run(main()))
