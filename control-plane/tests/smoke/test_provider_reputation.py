"""Smoke check for provider reputation updates and scheduling impact."""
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
from manifest_access_fixture import (
    FileService,
    TransferService,
    activate_data_plane,
    complete_plan_for_success,
)


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    trusted_provider = f"reputation-trusted-{suffix}"
    penalized_provider = f"reputation-penalized-{suffix}"
    consumer_id = f"reputation-consumer-{suffix}"
    second_consumer_id = f"reputation-consumer2-{suffix}"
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

        participants = [trusted_provider, penalized_provider, consumer_id, second_consumer_id]
        try:
            for node_id, role in [
                (trusted_provider, "provider"),
                (penalized_provider, "provider"),
                (consumer_id, "consumer"),
                (second_consumer_id, "consumer"),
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
                        rtt_ms=20,
                        packet_loss_pct=0,
                        cpu_usage_pct=5,
                        memory_usage_pct=10,
                        free_bandwidth_mbps=500,
                        roles=role,
                        capabilities="http_range",
                    ),
                )

            await activate_data_plane(
                session,
                provider_ids=[trusted_provider, penalized_provider],
                consumer_ids=[consumer_id, second_consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=2048,
                    file_name="reputation-choice.bin",
                    created_by=trusted_provider,
                )
            )
            for provider_id, reputation_score in [(trusted_provider, 0.90), (penalized_provider, 0.20)]:
                inventory = await file_service.declare_inventory(
                    provider_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{provider_id}.example.test/agent/files/{content_hash}",
                        current_load=0.2,
                    ),
                )
                # Reputation is control-plane evidence, never Provider input.
                await file_service.inventory_repo.update_by_inventory_id(
                    inventory.inventory_id,
                    {"reputation_score": reputation_score},
                )

            availability = await file_service.search_with_availability("reputation-choice", providers_per_file=5)
            assert availability[0].best_provider is not None
            assert availability[0].best_provider.provider_id == trusted_provider
            assert availability[0].best_provider.reputation_score == 0.90
            assert availability[0].best_provider.global_reputation_score is None
            assert "reputation=" in availability[0].best_provider.reason
            assert "global_reputation=1.00" in availability[0].best_provider.reason

            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash)
            )
            assert request.status == "planned"
            plan = (await transfer_service.list_plans_for_request(request.request_id))[0]
            selected = json.loads(plan.selected_providers_json)[0]
            assert selected["provider_id"] == trusted_provider
            assert "reputation=" in selected["reason"]
            assert "global_reputation=1.00" in selected["reason"]

            worker_id = f"smoke-{consumer_id}"
            await transfer_service.claim_plan(plan.plan_id, worker_id=worker_id)
            success_metadata = await complete_plan_for_success(
                transfer_service,
                plan,
                worker_id=worker_id,
            )
            await transfer_service.create_report(
                plan.plan_id,
                TransferReportCreate(
                    plan_id=plan.plan_id,
                    participant_id=consumer_id,
                    success=True,
                    bytes_transferred=2048,
                    duration_ms=10,
                    avg_mbps=1.0,
                    metadata_json=success_metadata,
                ),
            )
            trusted_inventory = await inventory_repo.get_for_provider_content(trusted_provider, content_hash)
            assert trusted_inventory is not None
            assert trusted_inventory.success_count == 1
            assert trusted_inventory.last_success_at is not None
            assert trusted_inventory.reputation_score > 0.90

            penalized_before = await inventory_repo.get_for_provider_content(penalized_provider, content_hash)
            assert penalized_before is not None
            previous_reputation = penalized_before.reputation_score
            await inventory_repo.mark_failure(penalized_provider, content_hash, cooldown_until=penalized_before.updated_at)
            penalized_after = await inventory_repo.get_for_provider_content(penalized_provider, content_hash)
            assert penalized_after is not None
            assert penalized_after.failure_count == 1
            assert penalized_after.reputation_score < previous_reputation

            second_request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=second_consumer_id, content_hash=content_hash)
            )
            assert second_request.status == "planned"
            second_plan = (await transfer_service.list_plans_for_request(second_request.request_id))[0]
            second_selected = json.loads(second_plan.selected_providers_json)[0]
            assert second_selected["provider_id"] == trusted_provider
            print("provider_reputation_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_(participants))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id.in_([consumer_id, second_consumer_id]))
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id.in_([consumer_id, second_consumer_id]))
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_(participants))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_(participants))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
