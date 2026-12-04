"""Smoke check for failed plan retry with provider exclusion."""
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
    first_provider = f"retry-first-{suffix}"
    backup_provider = f"retry-backup-{suffix}"
    consumer_id = f"retry-consumer-{suffix}"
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
                (first_provider, "provider", 900),
                (backup_provider, "provider", 400),
                (consumer_id, "consumer", 100),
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
                provider_ids=[first_provider, backup_provider],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(content_hash=content_hash, size_bytes=1024, file_name="retry.bin", created_by=first_provider)
            )
            for node_id in [first_provider, backup_provider]:
                await file_service.declare_inventory(
                    node_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{node_id}.example.test/agent/files/{content_hash}",
                        current_load=0.1,
                    ),
                )

            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash)
            )
            assert request.status == "planned"
            first_plan = (await transfer_service.list_plans_for_request(request.request_id))[0]
            first_selected = json.loads(first_plan.selected_providers_json)[0]
            assert first_selected["provider_id"] == first_provider

            await transfer_service.claim_plan(first_plan.plan_id, worker_id=f"smoke-{consumer_id}")
            report = await transfer_service.create_report(
                first_plan.plan_id,
                TransferReportCreate(
                    plan_id=first_plan.plan_id,
                    participant_id=consumer_id,
                    bytes_transferred=128,
                    duration_ms=10,
                    avg_mbps=0.1,
                    success=False,
                    error_code="download_failed",
                    metadata_json=json.dumps(
                        {"providers_failed": [first_selected["provider_id"]]}
                    ),
                ),
            )
            assert report.success is False
            plans = await transfer_service.list_plans_for_request(request.request_id, limit=10)
            active_plans = [plan for plan in plans if plan.status == "active"]
            assert len(active_plans) == 1
            retry_selected = json.loads(active_plans[0].selected_providers_json)[0]
            assert retry_selected["provider_id"] == backup_provider
            refreshed = await transfer_service.get_request(request.request_id)
            assert refreshed is not None
            assert refreshed.status == "planned"
            print("failed_plan_retry_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([first_provider, backup_provider, consumer_id]))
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
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([first_provider, backup_provider, consumer_id]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([first_provider, backup_provider, consumer_id]))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
