"""Smoke check for provider selection constraints."""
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
    us_provider = f"constraint-us-{suffix}"
    eu_provider = f"constraint-eu-{suffix}"
    consumer_id = f"constraint-consumer-{suffix}"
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
            for node_id, role, region, bandwidth in [
                (us_provider, "provider", "US", 900),
                (eu_provider, "provider", "GB", 300),
                (consumer_id, "consumer", "GB", 100),
            ]:
                await node_service.register_node(
                    NodeCreate(
                        name=node_id,
                        node_id=node_id,
                        ip_address="127.0.0.1",
                        region=region,
                        roles=role,
                        capabilities="http_range",
                    )
                )
                await node_service.approve_node(node_id)
                await node_service.process_heartbeat(
                    node_id,
                    NodeHeartbeatUpdate(
                        rtt_ms=10,
                        packet_loss_pct=0,
                        cpu_usage_pct=5,
                        memory_usage_pct=10,
                        free_bandwidth_mbps=bandwidth,
                        region=region,
                        roles=role,
                        capabilities="http_range",
                    ),
                )
            await activate_data_plane(
                session,
                provider_ids=[us_provider, eu_provider],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=1024,
                    file_name="constraint-demo.bin",
                    created_by=us_provider,
                )
            )
            await file_service.declare_inventory(
                us_provider,
                ProviderInventoryCreate(
                    content_hash=content_hash,
                    protocols="http_range,quic",
                    endpoint_hint=f"https://{us_provider}.example.test/agent/files/{content_hash}",
                    current_load=0.1,
                ),
            )
            await file_service.declare_inventory(
                eu_provider,
                ProviderInventoryCreate(
                    content_hash=content_hash,
                    protocols="http_range",
                    endpoint_hint=f"https://{eu_provider}.example.test/agent/files/{content_hash}",
                    current_load=0.7,
                ),
            )

            constraints = json.dumps({"target_region": "GB", "max_provider_load": 0.8, "required_protocols": ["http_range"]})
            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash, constraints_json=constraints)
            )
            assert request.status == "planned"
            plan = (await transfer_service.list_plans_for_request(request.request_id))[0]
            selected = json.loads(plan.selected_providers_json)[0]
            assert selected["provider_id"] == eu_provider

            availability = await file_service.search_with_availability(
                "constraint-demo",
                constraints_json=json.dumps({"required_protocols": ["quic"], "min_bandwidth_mbps": 500}),
            )
            assert availability[0].available_provider_count == 1
            assert availability[0].best_provider is not None
            assert availability[0].best_provider.provider_id == us_provider

            impossible = await transfer_service.create_request(
                TransferRequestCreate(
                    consumer_id=consumer_id,
                    content_hash=content_hash,
                    constraints_json=json.dumps({"target_region": "JP"}),
                )
            )
            assert impossible.status == "pending"
            print("provider_constraints_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([us_provider, eu_provider, consumer_id]))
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
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([us_provider, eu_provider, consumer_id]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([us_provider, eu_provider, consumer_id]))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
