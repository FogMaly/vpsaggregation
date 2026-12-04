"""Smoke check for syncing provider manifests into control-plane services."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agent.provider_sync import sync_manifests, sync_root
from app.core.db import async_session_factory, engine, init_db
from app.core.enums import NodeStatus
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
    provider_id = f"sync-provider-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)

        try:
            node = await node_service.register_node(
                NodeCreate(
                    name="sync provider",
                    node_id=provider_id,
                    ip_address="127.0.0.9",
                    region="LOCAL",
                    roles="provider",
                    capabilities="http_range",
                )
            )
            assert node.status == NodeStatus.DRAFT
            assert await node_service.approve_node(provider_id)
            healthy = await node_service.process_heartbeat(
                provider_id,
                NodeHeartbeatUpdate(
                    rtt_ms=5,
                    packet_loss_pct=0,
                    cpu_usage_pct=5,
                    memory_usage_pct=10,
                    free_bandwidth_mbps=250,
                    roles="provider",
                    capabilities="http_range",
                ),
            )
            assert healthy is not None
            assert healthy.status == NodeStatus.HEALTHY
            await activate_data_plane(session, provider_ids=[provider_id])

            result = sync_manifests(
                [
                    {
                        "content_hash": content_hash,
                        "size_bytes": 1234,
                        "file_name": "sync-smoke.bin",
                        "mime_type": "application/octet-stream",
                        "chunk_size": 1048576,
                    }
                ],
                control_url="memory://unused",
                provider_id=provider_id,
                endpoint_base="http://127.0.0.9:18080",
                dry_run=True,
            )
            assert result["synced"] == 1
            manifest_payload = result["items"][0]["manifest"]
            inventory_payload = result["items"][0]["inventory"]

            manifest = await file_service.upsert_manifest(FileManifestCreate(**manifest_payload))
            inventory = await file_service.declare_inventory(provider_id, ProviderInventoryCreate(**inventory_payload))
            assert manifest.content_hash == content_hash
            assert inventory.content_hash == content_hash
            assert inventory.endpoint_hint == f"http://127.0.0.9:18080/agent/files/{content_hash}"

            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "real.txt").write_text("sync root test", encoding="utf-8")
                dry = sync_root(
                    root,
                    control_url="memory://unused",
                    provider_id=provider_id,
                    endpoint_base="http://127.0.0.9:18080",
                    dry_run=True,
                )
                assert dry["synced"] == 1
                assert dry["items"][0]["manifest"]["file_name"] == "real.txt"

            print("provider_sync_ok")
        finally:
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.provider_id == provider_id)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source == provider_id)
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id == provider_id)
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
