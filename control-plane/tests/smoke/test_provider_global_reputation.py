"""Smoke check that provider-level reputation affects scheduling across files."""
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
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    bad_provider = f"globalrep-bad-{suffix}"
    good_provider = f"globalrep-good-{suffix}"
    first_consumer = f"globalrep-consumer1-{suffix}"
    second_consumer = f"globalrep-consumer2-{suffix}"
    first_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"
    second_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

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
        participants = [bad_provider, good_provider, first_consumer, second_consumer]
        content_hashes = [first_hash, second_hash]
        try:
            for node_id, role in [
                (bad_provider, "provider"),
                (good_provider, "provider"),
                (first_consumer, "consumer"),
                (second_consumer, "consumer"),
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
                        rtt_ms=15,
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
                provider_ids=[bad_provider, good_provider],
                consumer_ids=[first_consumer, second_consumer],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(content_hash=first_hash, size_bytes=100, file_name="global-reputation-a.bin", created_by=bad_provider)
            )
            await file_service.upsert_manifest(
                FileManifestCreate(content_hash=second_hash, size_bytes=200, file_name="global-reputation-b.bin", created_by=good_provider)
            )
            await file_service.declare_inventory(
                bad_provider,
                ProviderInventoryCreate(
                    content_hash=first_hash,
                    endpoint_hint=f"https://{bad_provider}.example.test/agent/files/{first_hash}",
                    current_load=0.2,
                ),
            )
            for provider_id in [bad_provider, good_provider]:
                await file_service.declare_inventory(
                    provider_id,
                    ProviderInventoryCreate(
                        content_hash=second_hash,
                        endpoint_hint=f"https://{provider_id}.example.test/agent/files/{second_hash}",
                        current_load=0.2,
                    ),
                )

            first_request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=first_consumer, content_hash=first_hash)
            )
            assert first_request.status == "planned"
            first_plan = (await transfer_service.list_plans_for_request(first_request.request_id))[0]
            first_selected = json.loads(first_plan.selected_providers_json)[0]
            assert first_selected["provider_id"] == bad_provider

            await transfer_service.claim_plan(first_plan.plan_id, worker_id=f"smoke-{first_consumer}")
            await transfer_service.create_report(
                first_plan.plan_id,
                TransferReportCreate(
                    plan_id=first_plan.plan_id,
                    participant_id=first_consumer,
                    success=False,
                    error_code="download_failed",
                    metadata_json=json.dumps(
                        {"providers_failed": [bad_provider]}
                    ),
                ),
            )
            bad_global = await reputation_repo.get_by_provider_id(bad_provider)
            assert bad_global is not None
            assert bad_global.failure_count == 1
            assert bad_global.reputation_score < 1.0

            availability = await file_service.search_with_availability("global-reputation-b", providers_per_file=5)
            assert availability[0].best_provider is not None
            assert availability[0].best_provider.provider_id == good_provider
            assert availability[0].best_provider.global_reputation_score is None
            penalized = next(item for item in availability[0].providers if item.provider_id == bad_provider)
            assert penalized.global_reputation_score is not None
            assert bad_global.reputation_score <= penalized.global_reputation_score <= 1.0
            assert "global_reputation=" in penalized.reason

            second_request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=second_consumer, content_hash=second_hash)
            )
            assert second_request.status == "planned"
            second_plan = (await transfer_service.list_plans_for_request(second_request.request_id))[0]
            second_selected = json.loads(second_plan.selected_providers_json)[0]
            assert second_selected["provider_id"] == good_provider
            print("provider_global_reputation_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_(participants))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id.in_([first_consumer, second_consumer]))
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id.in_([first_consumer, second_consumer]))
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash.in_(content_hashes))
            )
            await reputation_repo.session.execute(
                reputation_repo.model.__table__.delete().where(reputation_repo.model.provider_id.in_([bad_provider, good_provider]))
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash.in_(content_hashes))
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
