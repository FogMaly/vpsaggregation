"""Smoke check for storage backup overview."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    user_a = f"storage-user-a-{suffix}"
    user_b = f"storage-user-b-{suffix}"
    hashes = [f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}" for _ in range(3)]

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)

        try:
            for node_id in [user_a, user_b]:
                await node_service.register_node(
                    NodeCreate(
                        name=node_id,
                        node_id=node_id,
                        ip_address="127.0.0.1",
                        region="LOCAL",
                        roles="user",
                        capabilities="http_range,storage",
                    )
                )
                await node_service.approve_node(node_id)

            await activate_data_plane(session, provider_ids=[user_a, user_b])
            for index, content_hash in enumerate(hashes):
                await file_service.upsert_manifest(
                    FileManifestCreate(
                        content_hash=content_hash,
                        size_bytes=1024 * (index + 1),
                        file_name=f"storage-{index}.bin",
                        created_by=user_a,
                    )
                )

            await file_service.declare_inventory(user_a, ProviderInventoryCreate(content_hash=hashes[1]))
            await file_service.declare_inventory(user_a, ProviderInventoryCreate(content_hash=hashes[2]))
            await file_service.declare_inventory(user_b, ProviderInventoryCreate(content_hash=hashes[2]))

            overview = await file_service.storage_overview(limit=10, bytes_transferred=4096)
            states = {item.content_hash: item.backup_state for item in overview.files if item.content_hash in hashes}
            assert states[hashes[0]] == "missing"
            assert states[hashes[1]] == "single_replica"
            assert states[hashes[2]] == "replicated"
            assert overview.metrics.file_count >= 3
            assert overview.metrics.missing_backup_count >= 1
            assert overview.metrics.single_replica_count >= 1
            assert overview.metrics.replicated_file_count >= 1
            assert overview.metrics.bytes_transferred == 4096
            print("storage_overview_ok")
        finally:
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.provider_id.in_([user_a, user_b]))
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash.in_(hashes))
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([user_a, user_b]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([user_a, user_b]))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
