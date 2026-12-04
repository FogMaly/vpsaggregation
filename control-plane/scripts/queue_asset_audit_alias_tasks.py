#!/usr/bin/env python3
"""Queue asset audit tasks for agent path node_id aliases and map them back later."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.db import async_session_factory, engine, prepare_database
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.remote_exec_service import RemoteExecService
from scripts.queue_asset_audit_tasks import ASSET_AUDIT_COMMAND

ALIAS_PATH = Path('/root/workspace/inventory/komari-agent-alias-map.json')

async def main() -> int:
    alias = json.loads(ALIAS_PATH.read_text(encoding='utf-8'))
    await prepare_database()
    queued=[]
    async with async_session_factory() as session:
        service=RemoteExecService(RemoteExecRepository(session), NodeRepository(session))
        for agent_node_id, canonical_node_id in alias.items():
            task=await service.create_asset_audit_task(
                agent_node_id,
                ASSET_AUDIT_COMMAND,
                timeout_seconds=90,
                require_known_node=False,
            )
            if task:
                queued.append({'task_id':task.task_id,'agent_node_id':agent_node_id,'canonical_node_id':canonical_node_id})
        await session.commit()
    await engine.dispose()
    Path('/root/workspace/inventory/komari-agent-alias-queued.json').write_text(json.dumps(queued,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'queued':len(queued),'tasks':queued},ensure_ascii=False,indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
