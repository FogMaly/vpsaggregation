"""Smoke check for search results with provider availability summaries."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    fast_provider = f"avail-fast-{suffix}"
    slow_provider = f"avail-slow-{suffix}"
    disabled_provider = f"avail-disabled-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)

        try:
            for node_id, bandwidth, rtt in [
                (fast_provider, 900, 5),
                (slow_provider, 100, 100),
                (disabled_provider, 1000, 1),
            ]:
                await node_service.register_node(
                    NodeCreate(
                        name=node_id,
                        node_id=node_id,
                        ip_address="127.0.0.1",
                        region="LOCAL",
                        roles="provider",
                        capabilities="http_range",
                    )
                )
                await node_service.approve_node(node_id)
                await node_service.process_heartbeat(
                    node_id,
                    NodeHeartbeatUpdate(
                        rtt_ms=rtt,
                        packet_loss_pct=0,
                        cpu_usage_pct=5,
                        memory_usage_pct=10,
                        free_bandwidth_mbps=bandwidth,
                        roles="provider",
                        capabilities="http_range",
                    ),
                )
            await activate_data_plane(
                session,
                provider_ids=[fast_provider, slow_provider, disabled_provider],
            )

            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=4096,
                    file_name="availability-demo.bin",
                    metadata_json='{"tag":"availability"}',
                    created_by=fast_provider,
                )
            )
            for node_id, load in [(fast_provider, 0.1), (slow_provider, 0.8), (disabled_provider, 0.0)]:
                await file_service.declare_inventory(
                    node_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{node_id}.example.test/agent/files/{content_hash}",
                        max_bandwidth_mbps=500,
                        current_load=load,
                    ),
                )
            await node_service.update_node(disabled_provider, __import__("app.models.node", fromlist=["NodeUpdate"]).NodeUpdate(status="disabled"))

            results = await file_service.search_with_availability("availability-demo", providers_per_file=10)
            assert len(results) == 1
            result = results[0]
            assert result.manifest.content_hash == content_hash
            assert result.available_provider_count == 2
            assert result.best_provider is not None
            assert result.best_provider.provider_id == fast_provider
            provider_ids = [provider.provider_id for provider in result.providers]
            assert slow_provider in provider_ids
            assert disabled_provider not in provider_ids
            print("search_availability_ok")
        finally:
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(
                    event_repo.model.source.in_([fast_provider, slow_provider, disabled_provider])
                )
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(
                    node_repo.model.node_id.in_([fast_provider, slow_provider, disabled_provider])
                )
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
