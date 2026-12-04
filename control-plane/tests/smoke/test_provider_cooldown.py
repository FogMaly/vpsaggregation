"""Smoke check for provider failure memory and cooldown filtering."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.models.transfer import TransferReportCreate, TransferRequestCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    primary = f"cooldown-primary-{suffix}"
    backup = f"cooldown-backup-{suffix}"
    consumer = f"cooldown-consumer-{suffix}"
    second_consumer = f"cooldown-consumer2-{suffix}"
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
            for node_id, role, bandwidth in [
                (primary, "provider", 900),
                (backup, "provider", 300),
                (consumer, "consumer", 100),
                (second_consumer, "consumer", 100),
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
                        rtt_ms=10,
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
                provider_ids=[primary, backup],
                consumer_ids=[consumer, second_consumer],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(content_hash=content_hash, size_bytes=1024, file_name="cooldown.bin", created_by=primary)
            )
            for node_id in [primary, backup]:
                await file_service.declare_inventory(
                    node_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{node_id}.example.test/agent/files/{content_hash}",
                    ),
                )

            request = await transfer_service.create_request(TransferRequestCreate(consumer_id=consumer, content_hash=content_hash))
            first_plan = (await transfer_service.list_plans_for_request(request.request_id))[0]
            assert json.loads(first_plan.selected_providers_json)[0]["provider_id"] == primary

            await transfer_service.claim_plan(first_plan.plan_id, worker_id=f"smoke-{consumer}")
            await transfer_service.create_report(
                first_plan.plan_id,
                TransferReportCreate(
                    plan_id=first_plan.plan_id,
                    participant_id=consumer,
                    success=False,
                    error_code="download_failed",
                    metadata_json=json.dumps({"providers_failed": [primary]}),
                ),
            )
            primary_inventory = await inventory_repo.get_for_provider_content(primary, content_hash)
            assert primary_inventory is not None
            assert primary_inventory.failure_count == 1
            assert primary_inventory.reputation_score < 1.0
            assert primary_inventory.cooldown_until is not None
            assert primary_inventory.cooldown_until > datetime.utcnow()
            original_inventory_id = primary_inventory.inventory_id
            original_cooldown_until = primary_inventory.cooldown_until

            refreshed_inventory = await file_service.declare_inventory(
                primary,
                ProviderInventoryCreate(
                    content_hash=content_hash,
                    endpoint_hint=f"https://{primary}.example.test/refreshed/{content_hash}",
                    max_bandwidth_mbps=950,
                    current_load=0.1,
                ),
            )
            assert refreshed_inventory.inventory_id == original_inventory_id
            assert refreshed_inventory.failure_count == 1
            assert refreshed_inventory.reputation_score == primary_inventory.reputation_score
            assert refreshed_inventory.cooldown_until == original_cooldown_until
            assert refreshed_inventory.endpoint_hint == f"https://{primary}.example.test/refreshed/{content_hash}"

            second_request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=second_consumer, content_hash=content_hash)
            )
            assert second_request.status == "planned"
            second_plan = (await transfer_service.list_plans_for_request(second_request.request_id))[0]
            assert json.loads(second_plan.selected_providers_json)[0]["provider_id"] == backup
            availability = await file_service.search_with_availability("cooldown", providers_per_file=5)
            assert availability[0].best_provider is not None
            assert availability[0].best_provider.provider_id == backup
            print("provider_cooldown_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([primary, backup, consumer, second_consumer]))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id.in_([consumer, second_consumer]))
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id.in_([consumer, second_consumer]))
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([primary, backup, consumer, second_consumer]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([primary, backup, consumer, second_consumer]))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
