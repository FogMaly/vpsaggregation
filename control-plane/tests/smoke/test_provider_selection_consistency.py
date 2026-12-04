"""Smoke check that search recommendation and download planning choose the same provider."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.models.transfer import TransferRequestCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    best_provider = f"consistent-best-{suffix}"
    other_provider = f"consistent-other-{suffix}"
    consumer_id = f"consistent-consumer-{suffix}"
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
            for node_id, role, bandwidth, rtt, load in [
                (best_provider, "provider", 800, 8, 0.1),
                (other_provider, "provider", 100, 120, 0.8),
                (consumer_id, "consumer", 100, 20, 0.0),
            ]:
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
                        rtt_ms=rtt,
                        packet_loss_pct=0,
                        cpu_usage_pct=5,
                        memory_usage_pct=10,
                        free_bandwidth_mbps=bandwidth,
                        roles=role,
                        capabilities="http_range",
                    ),
                )
            await activate_data_plane(
                session,
                provider_ids=[best_provider, other_provider],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=512,
                    file_name="consistent-choice.bin",
                    created_by=best_provider,
                )
            )
            for node_id, load in [(best_provider, 0.1), (other_provider, 0.8)]:
                await file_service.declare_inventory(
                    node_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{node_id}.example.test/agent/files/{content_hash}",
                        current_load=load,
                    ),
                )

            availability = await file_service.search_with_availability("consistent-choice", providers_per_file=5)
            assert availability[0].best_provider is not None
            assert availability[0].best_provider.provider_id == best_provider

            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash)
            )
            assert request.status == "planned"
            plans = await transfer_service.list_plans_for_request(request.request_id)
            selected = json.loads(plans[0].selected_providers_json)[0]
            assert selected["provider_id"] == availability[0].best_provider.provider_id
            print("provider_selection_consistency_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([best_provider, other_provider, consumer_id]))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id == consumer_id)
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id == consumer_id)
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(
                    event_repo.model.source.in_([best_provider, other_provider, consumer_id])
                )
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(
                    node_repo.model.node_id.in_([best_provider, other_provider, consumer_id])
                )
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
