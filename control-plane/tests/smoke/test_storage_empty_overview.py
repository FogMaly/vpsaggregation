"""Smoke check that storage overview stays empty until a storage device is assigned."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.node import NodeCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.services.file_service import FileService
from app.services.node_service import NodeService


async def main() -> None:
    await init_db()
    node_id = "storage-empty-node"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)

        try:
            await node_service.register_node(
                NodeCreate(
                    name=node_id,
                    node_id=node_id,
                    ip_address="127.0.0.1",
                    region="LOCAL",
                    disk_total_gb=128,
                    disk_used_pct=40,
                    roles="user",
                    capabilities="http_range,storage",
                )
            )
            await node_service.approve_node(node_id)

            overview = await file_service.storage_overview(limit=10, bytes_transferred=1234)
            assert overview.files == []
            assert overview.metrics.file_count == 0
            assert overview.metrics.total_size_bytes == 0
            assert overview.metrics.storage_node_count == 0
            assert overview.metrics.compatibility_mode is False
            assert overview.metrics.bytes_transferred == 1234
            print("storage_empty_overview_ok")
        finally:
            await event_repo.session.execute(event_repo.model.__table__.delete().where(event_repo.model.source == node_id))
            await node_repo.session.execute(node_repo.model.__table__.delete().where(node_repo.model.node_id == node_id))
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
