"""Smoke check for transfer strategy versions and active scheduling weights."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.models.strategy import TransferStrategyCreate, TransferStrategyWeights
from app.models.transfer import TransferRequestCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.strategy_repo import TransferStrategyAuditRepository, TransferStrategyRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.node_service import NodeService
from app.services.strategy_service import StrategyService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    bandwidth_provider = f"strategy-bandwidth-{suffix}"
    latency_provider = f"strategy-latency-{suffix}"
    consumer_id = f"strategy-consumer-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        request_repo = TransferRequestRepository(session)
        plan_repo = DownloadPlanRepository(session)
        report_repo = TransferReportRepository(session)
        strategy_repo = TransferStrategyRepository(session)
        audit_repo = TransferStrategyAuditRepository(session)
        strategy_service = StrategyService(strategy_repo, audit_repo)

        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo, strategy_service=strategy_service)
        transfer_service = TransferService(
            request_repo,
            plan_repo,
            report_repo,
            manifest_repo,
            inventory_repo,
            node_repo,
            strategy_service=strategy_service,
        )

        try:
            for node_id, role, bandwidth, rtt in [
                (bandwidth_provider, "provider", 1000, 140),
                (latency_provider, "provider", 100, 5),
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
                provider_ids=[bandwidth_provider, latency_provider],
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=2048,
                    file_name="strategy.bin",
                    created_by=bandwidth_provider,
                )
            )
            for provider_id in [bandwidth_provider, latency_provider]:
                await file_service.declare_inventory(
                    provider_id,
                    ProviderInventoryCreate(
                        content_hash=content_hash,
                        endpoint_hint=f"https://{provider_id}.example.test/agent/files/{content_hash}",
                        current_load=0.1,
                    ),
                )

            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_id, content_hash=content_hash),
                auto_plan=False,
            )
            initial_candidates = await transfer_service.list_candidate_providers(request.request_id, limit=10)
            assert initial_candidates.candidates[0].provider_id == bandwidth_provider

            bandwidth_strategy = await strategy_service.create_strategy(
                TransferStrategyCreate(
                    name="bandwidth-heavy",
                    weights=TransferStrategyWeights(
                        health=1,
                        bandwidth=2,
                        latency=0,
                        load=1,
                        reputation=1,
                        priority=1,
                    ),
                    activate=True,
                ),
                actor="smoke",
            )
            assert bandwidth_strategy.is_active is True

            draft = await strategy_service.create_strategy(
                TransferStrategyCreate(
                    name="latency-heavy",
                    weights=TransferStrategyWeights(
                        health=1,
                        bandwidth=0,
                        latency=2,
                        load=1,
                        reputation=1,
                        priority=1,
                    ),
                    activate=True,
                ),
                actor="smoke",
            )
            assert draft.is_active is True
            listed = await strategy_service.list_strategies(limit=10)
            assert listed.active_strategy_id == draft.strategy_id
            assert listed.rollback_strategy_id == bandwidth_strategy.strategy_id
            smoke_audits = [audit for audit in listed.audits if audit.strategy_id == draft.strategy_id]
            assert {audit.action for audit in smoke_audits} >= {"create", "activate"}
            assert all(audit.actor == "smoke" for audit in smoke_audits)

            adjusted_candidates = await transfer_service.list_candidate_providers(request.request_id, limit=10)
            assert adjusted_candidates.candidates[0].provider_id == latency_provider
            assert adjusted_candidates.candidates[0].score_breakdown["components"]["latency"]["weight"] > 0

            preview_candidates = await transfer_service.preview_candidate_providers(
                request.request_id,
                TransferStrategyWeights(
                    health=1,
                    bandwidth=2,
                    latency=0,
                    load=1,
                    reputation=1,
                    priority=1,
                ),
                limit=10,
            )
            assert preview_candidates.candidates[0].provider_id == bandwidth_provider
            assert preview_candidates.preview_impact is not None
            assert preview_candidates.preview_impact.changed is True
            assert preview_candidates.preview_impact.original_top_provider_id == latency_provider
            assert preview_candidates.preview_impact.preview_top_provider_id == bandwidth_provider
            still_active_candidates = await transfer_service.list_candidate_providers(request.request_id, limit=10)
            assert still_active_candidates.candidates[0].provider_id == latency_provider
            impact = await transfer_service.preview_recent_request_impact(
                TransferStrategyWeights(
                    health=1,
                    bandwidth=2,
                    latency=0,
                    load=1,
                    reputation=1,
                    priority=1,
                ),
                consumer_id=consumer_id,
                limit=10,
            )
            assert impact.checked_count >= 1
            assert impact.changed_count >= 1
            assert impact.changed_ratio > 0
            assert impact.risk_level in {"medium", "high"}
            assert any(item.request_id == request.request_id and item.changed for item in impact.items)

            rollback = await strategy_service.rollback_active_strategy(actor="smoke")
            assert rollback is not None
            assert rollback.strategy_id == bandwidth_strategy.strategy_id
            listed_after_rollback = await strategy_service.list_strategies(limit=10)
            assert listed_after_rollback.active_strategy_id == bandwidth_strategy.strategy_id
            assert listed_after_rollback.rollback_strategy_id == draft.strategy_id
            assert any(audit.action == "rollback" and audit.strategy_id == bandwidth_strategy.strategy_id for audit in listed_after_rollback.audits)
            rollback_candidates = await transfer_service.list_candidate_providers(request.request_id, limit=10)
            assert rollback_candidates.candidates[0].provider_id == bandwidth_provider
            print("transfer_strategy_ok")
        finally:
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.participant_id.in_([bandwidth_provider, latency_provider, consumer_id]))
            )
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.consumer_id == consumer_id)
            )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.consumer_id == consumer_id)
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.provider_id.in_([bandwidth_provider, latency_provider]))
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_([bandwidth_provider, latency_provider, consumer_id]))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_([bandwidth_provider, latency_provider, consumer_id]))
            )
            await audit_repo.session.execute(
                audit_repo.model.__table__.delete().where(audit_repo.model.actor == "smoke")
            )
            await strategy_repo.session.execute(
                strategy_repo.model.__table__.delete().where(strategy_repo.model.created_by == "smoke")
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
