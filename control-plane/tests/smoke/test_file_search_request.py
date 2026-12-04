"""Smoke check for file manifest search and request-by-search."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.models.transfer import TransferRequestBySearchCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    provider_id = f"search-provider-{suffix}"
    consumer_id = f"search-consumer-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        request_repo = TransferRequestRepository(session)
        plan_repo = DownloadPlanRepository(session)
        report_repo = TransferReportRepository(session)

        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)
        transfer_service = TransferService(request_repo, plan_repo, report_repo, manifest_repo, inventory_repo, node_repo)

        try:
            for node_id, role in [(provider_id, "provider"), (consumer_id, "consumer")]:
                await node_service.register_node(
                    NodeCreate(
                        name=node_id,
                        node_id=node_id,
                        ip_address="127.0.0.1",
                        region="LOCAL",
                        roles=role,
                        capabilities="http_range",
                    )
                )
                await node_service.approve_node(node_id)
                await node_service.process_heartbeat(
                    node_id,
                    NodeHeartbeatUpdate(
                        rtt_ms=5,
                        packet_loss_pct=0,
                        cpu_usage_pct=5,
                        memory_usage_pct=10,
                        free_bandwidth_mbps=300,
                        roles=role,
                        capabilities="http_range",
                    ),
                )

            await activate_data_plane(
                session,
                provider_ids=[provider_id],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=2048,
                    file_name="family-photo-2026.jpg",
                    mime_type="image/jpeg",
                    created_by=provider_id,
                    metadata_json='{"album":"family","year":2026}',
                )
            )
            matches = await file_service.search_manifests("family-photo", limit=10)
            assert len(matches) == 1
            assert matches[0].content_hash == content_hash
            metadata_matches = await file_service.search_manifests("2026", limit=10)
            assert any(item.content_hash == content_hash for item in metadata_matches)

            await file_service.declare_inventory(
                provider_id,
                ProviderInventoryCreate(
                    content_hash=content_hash,
                    endpoint_hint=f"https://{provider_id}.example.test/agent/files/{content_hash}",
                    max_bandwidth_mbps=300,
                ),
            )
            request = await transfer_service.create_request_by_search(
                TransferRequestBySearchCreate(consumer_id=consumer_id, query="family-photo", auto_plan=True)
            )
            assert request.content_hash == content_hash
            assert request.status == "planned"
            exact = await transfer_service.create_request_by_search(
                TransferRequestBySearchCreate(
                    consumer_id=consumer_id,
                    query="family-photo-2026.jpg",
                    require_exact=True,
                    auto_plan=False,
                )
            )
            assert exact.content_hash == content_hash
            assert exact.status == "pending"
            print("file_search_request_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([provider_id, consumer_id]))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id == consumer_id)
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id == consumer_id)
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.provider_id == provider_id)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([provider_id, consumer_id]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([provider_id, consumer_id]))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
