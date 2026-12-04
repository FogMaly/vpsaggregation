"""Smoke check for scored candidate provider comparison."""
from __future__ import annotations

import asyncio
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
    fast_provider = f"candidate-fast-{suffix}"
    slow_provider = f"candidate-slow-{suffix}"
    weak_provider = f"candidate-weak-{suffix}"
    wrong_protocol_provider = f"candidate-proto-{suffix}"
    consumer_id = f"candidate-consumer-{suffix}"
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
            for node_id, role, bandwidth, rtt in [
                (fast_provider, "provider", 900, 5),
                (slow_provider, "provider", 100, 120),
                (weak_provider, "provider", 50, 15),
                (wrong_protocol_provider, "provider", 800, 15),
                (consumer_id, "consumer", 50, 10),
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
                provider_ids=[
                    fast_provider,
                    slow_provider,
                    weak_provider,
                    wrong_protocol_provider,
                ],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=2048,
                    file_name="candidate.bin",
                    created_by=fast_provider,
                )
            )
            for provider_id, load, protocols in [
                (fast_provider, 0.1, "http_range"),
                (slow_provider, 0.8, "http_range"),
                (weak_provider, 0.1, "http_range"),
                (wrong_protocol_provider, 0.1, "bitswap"),
            ]:
                await file_service.declare_inventory(
                    provider_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{provider_id}.example.test/agent/files/{content_hash}",
                        current_load=load,
                        protocols=protocols,
                    ),
                )

            constraints_json = '{"min_bandwidth_mbps": 80, "required_protocols": ["http_range"]}'
            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash, constraints_json=constraints_json)
            )
            candidates = await transfer_service.list_candidate_providers(request.request_id, limit=10)
            assert candidates.request_id == request.request_id
            assert candidates.selected_provider_id == fast_provider
            assert len(candidates.candidates) == 2
            assert candidates.candidates[0].provider_id == fast_provider
            assert candidates.candidates[0].score >= candidates.candidates[1].score
            assert candidates.candidates[0].score_breakdown["components"]["bandwidth"]["detail"]["mbps"] == 900
            assert candidates.candidates[0].score_breakdown["components"]["latency"]["detail"]["rtt_ms"] == 5
            rejected_by_provider = {item.provider_id: item for item in candidates.rejected}
            assert rejected_by_provider[weak_provider].reason_code == "bandwidth_too_low"
            assert rejected_by_provider[wrong_protocol_provider].reason_code == "protocol_mismatch"
            assert rejected_by_provider[weak_provider].detail["min_bandwidth_mbps"] == 80
            print("transfer_candidates_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([fast_provider, slow_provider, weak_provider, wrong_protocol_provider, consumer_id]))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id == consumer_id)
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id == consumer_id)
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.provider_id.in_([fast_provider, slow_provider, weak_provider, wrong_protocol_provider]))
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([fast_provider, slow_provider, weak_provider, wrong_protocol_provider, consumer_id]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([fast_provider, slow_provider, weak_provider, wrong_protocol_provider, consumer_id]))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
