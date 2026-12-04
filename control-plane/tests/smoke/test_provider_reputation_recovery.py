"""Smoke check for time-based provider reputation recovery."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import settings
from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.models.transfer import TransferRequestCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    recovered_provider = f"recover-old-{suffix}"
    neutral_provider = f"recover-neutral-{suffix}"
    consumer_id = f"recover-consumer-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"
    original_global_weight = settings.transfer.provider_global_reputation_weight
    original_weight_reputation = settings.transfer.weight_reputation
    original_weight_health = settings.transfer.weight_health_score
    original_weight_bandwidth = settings.transfer.weight_free_bandwidth
    original_weight_latency = settings.transfer.weight_latency
    original_weight_load = settings.transfer.weight_load
    original_weight_priority = settings.transfer.weight_manual_priority
    original_recovery_window = settings.transfer.provider_reputation_recovery_window_seconds

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        reputation_repo = ProviderReputationRepository(session)
        request_repo = TransferRequestRepository(session)
        plan_repo = DownloadPlanRepository(session)
        report_repo = TransferReportRepository(session)

        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo, reputation_repo)
        transfer_service = TransferService(
            request_repo,
            plan_repo,
            report_repo,
            manifest_repo,
            inventory_repo,
            node_repo,
            reputation_repo,
        )
        participants = [recovered_provider, neutral_provider, consumer_id]
        try:
            settings.transfer.provider_global_reputation_weight = 1.0
            settings.transfer.weight_reputation = 1.0
            settings.transfer.weight_health_score = 0.0
            settings.transfer.weight_free_bandwidth = 0.0
            settings.transfer.weight_latency = 0.0
            settings.transfer.weight_load = 0.0
            settings.transfer.weight_manual_priority = 0.0
            settings.transfer.provider_reputation_recovery_window_seconds = 60

            for node_id, role in [
                (recovered_provider, "provider"),
                (neutral_provider, "provider"),
                (consumer_id, "consumer"),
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
                        free_bandwidth_mbps=500,
                        roles=role,
                        capabilities="http_range",
                    ),
                )

            await activate_data_plane(
                session,
                provider_ids=[recovered_provider, neutral_provider],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=300,
                    file_name="reputation-recovery.bin",
                    created_by=recovered_provider,
                )
            )
            for provider_id in [recovered_provider, neutral_provider]:
                await file_service.declare_inventory(
                    provider_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{provider_id}.example.test/agent/files/{content_hash}",
                        current_load=0.2,
                    ),
                )

            recovered = await reputation_repo.ensure_provider(recovered_provider)
            neutral = await reputation_repo.ensure_provider(neutral_provider)
            old_failure_at = datetime.utcnow() - timedelta(seconds=120)
            recent_failure_at = datetime.utcnow()
            recovered.reputation_score = 0.2
            recovered.failure_count = 1
            recovered.last_failure_at = old_failure_at
            neutral.reputation_score = 0.8
            neutral.failure_count = 1
            neutral.last_failure_at = recent_failure_at
            await session.flush()

            availability = await file_service.search_with_availability("reputation-recovery", providers_per_file=5)
            assert availability[0].best_provider is not None
            assert availability[0].best_provider.provider_id == recovered_provider
            recovered_summary = next(item for item in availability[0].providers if item.provider_id == recovered_provider)
            neutral_summary = next(item for item in availability[0].providers if item.provider_id == neutral_provider)
            assert recovered_summary.global_reputation_score == 1.0
            assert neutral_summary.global_reputation_score is not None
            assert neutral_summary.global_reputation_score < 1.0
            assert "global_reputation=1.00" in recovered_summary.reason

            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash)
            )
            assert request.status == "planned"
            plan = (await transfer_service.list_plans_for_request(request.request_id))[0]
            selected = json.loads(plan.selected_providers_json)[0]
            assert selected["provider_id"] == recovered_provider
            print("provider_reputation_recovery_ok")
        finally:
            settings.transfer.provider_global_reputation_weight = original_global_weight
            settings.transfer.weight_reputation = original_weight_reputation
            settings.transfer.weight_health_score = original_weight_health
            settings.transfer.weight_free_bandwidth = original_weight_bandwidth
            settings.transfer.weight_latency = original_weight_latency
            settings.transfer.weight_load = original_weight_load
            settings.transfer.weight_manual_priority = original_weight_priority
            settings.transfer.provider_reputation_recovery_window_seconds = original_recovery_window
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_(participants))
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
            await reputation_repo.session.execute(
                reputation_repo.model.__table__.delete().where(reputation_repo.model.provider_id.in_([recovered_provider, neutral_provider]))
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
