"""Smoke checks for the current control-plane core flow."""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import settings
from app.core.db import async_session_factory, engine, init_db
from app.core.enums import Direction, IngressStatus, NodeStatus, TrafficClass
from app.models.ingress import IngressCreate
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate, NodeUpdate
from app.models.transfer import TransferReportCreate, TransferRequestCreate
from app.repositories.decision_repo import DecisionRepository
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository
from app.repositories.ingress_repo import IngressRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository, TransferReportRepository, TransferRequestRepository
from app.services.decision_service import DecisionService
from app.services.ingress_service import IngressService
from app.services.node_service import NodeService
from manifest_access_fixture import (
    FileService,
    TransferService,
    activate_data_plane,
    complete_plan_for_success,
)


def status_value(status: NodeStatus | str) -> str:
    return status.value if isinstance(status, NodeStatus) else str(status)


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    node_id = f"smoke-{suffix}"
    rejected_node_id = f"smoke-reject-{suffix}"
    provider_node_id = f"smoke-provider-{suffix}"
    consumer_node_id = f"smoke-consumer-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"
    ingress_id = f"ing-{suffix}"
    ingress_path = f"/smoke/{suffix}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        ingress_repo = IngressRepository(session)
        decision_repo = DecisionRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        request_repo = TransferRequestRepository(session)
        plan_repo = DownloadPlanRepository(session)
        report_repo = TransferReportRepository(session)

        node_service = NodeService(node_repo, event_repo)
        ingress_service = IngressService(ingress_repo, node_repo, event_repo)
        decision_service = DecisionService(decision_repo, node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)
        transfer_service = TransferService(request_repo, plan_repo, report_repo, manifest_repo, inventory_repo, node_repo)

        try:
            created = await node_service.register_node(
                NodeCreate(name="smoke", node_id=node_id, ip_address="127.0.0.1", region="LOCAL")
            )
            assert created.status == NodeStatus.DRAFT

            pre_approval_heartbeat = await node_service.process_heartbeat(
                node_id,
                NodeHeartbeatUpdate(
                    rtt_ms=10,
                    packet_loss_pct=0,
                    cpu_usage_pct=10,
                    memory_usage_pct=20,
                    free_bandwidth_mbps=100,
                ),
            )
            assert pre_approval_heartbeat is not None
            assert pre_approval_heartbeat.status == NodeStatus.DRAFT
            assert pre_approval_heartbeat.last_heartbeat_at is not None

            enabled = await node_service.approve_node(node_id)
            assert enabled is not None
            assert enabled.status == NodeStatus.ENABLED

            rejected = await node_service.register_node(NodeCreate(name="smoke reject", node_id=rejected_node_id))
            assert rejected.status == NodeStatus.DRAFT
            assert await node_service.reject_node(rejected_node_id) is True
            assert await node_service.get_node(rejected_node_id) is None

            healthy = await node_service.process_heartbeat(
                node_id,
                NodeHeartbeatUpdate(
                    rtt_ms=10,
                    packet_loss_pct=0,
                    cpu_usage_pct=10,
                    memory_usage_pct=20,
                    free_bandwidth_mbps=100,
                ),
            )
            assert healthy is not None
            assert healthy.status == NodeStatus.HEALTHY

            eligible = await node_service.get_eligible_routing_nodes()
            assert any(node.node_id == node_id for node in eligible)

            decision = await decision_service.make_decision(
                direction=Direction.EGRESS,
                ingress_path=ingress_path,
                traffic_class=TrafficClass.DEFAULT,
            )
            assert decision.selected_node_id == node_id

            ingress = await ingress_service.create_ingress(
                IngressCreate(
                    ingress_id=ingress_id,
                    path=ingress_path,
                    target_node_id=node_id,
                    ttl_seconds=120,
                ),
            )
            assert ingress.status == IngressStatus.PENDING

            published = await ingress_service.publish_ingress(ingress_id)
            assert published is not None
            assert published.status == IngressStatus.PUBLISHED
            assert published.expires_at is not None
            assert published.expires_at > datetime.utcnow()

            provider = await node_service.register_node(
                NodeCreate(
                    name="provider",
                    node_id=provider_node_id,
                    ip_address="127.0.0.2",
                    region="LOCAL",
                    role="worker",
                    roles="provider",
                    capabilities="http_range",
                )
            )
            consumer = await node_service.register_node(
                NodeCreate(
                    name="consumer",
                    node_id=consumer_node_id,
                    ip_address="127.0.0.3",
                    region="LOCAL",
                    role="worker",
                    roles="consumer",
                    capabilities="http_range",
                )
            )
            assert provider.status == NodeStatus.DRAFT
            assert consumer.status == NodeStatus.DRAFT
            assert await node_service.approve_node(provider_node_id)
            assert await node_service.approve_node(consumer_node_id)
            await node_service.process_heartbeat(
                provider_node_id,
                NodeHeartbeatUpdate(
                    rtt_ms=8,
                    packet_loss_pct=0,
                    cpu_usage_pct=8,
                    memory_usage_pct=16,
                    free_bandwidth_mbps=500,
                    roles="provider",
                    capabilities="http_range",
                ),
            )
            await node_service.process_heartbeat(
                consumer_node_id,
                NodeHeartbeatUpdate(
                    rtt_ms=12,
                    packet_loss_pct=0,
                    cpu_usage_pct=12,
                    memory_usage_pct=20,
                    free_bandwidth_mbps=100,
                    roles="consumer",
                    capabilities="http_range",
                ),
            )

            await activate_data_plane(
                session,
                provider_ids=[provider_node_id],
                consumer_ids=[consumer_node_id],
            )
            manifest = await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=4096,
                    file_name="smoke.bin",
                    chunk_size=4096,
                    created_by=provider_node_id,
                )
            )
            assert manifest.content_hash == content_hash

            inventory = await file_service.declare_inventory(
                provider_node_id,
                ProviderInventoryCreate(
                    provider_id=provider_node_id,
                    content_hash=content_hash,
                    endpoint_hint=f"https://{provider_node_id}.example.test/agent/files/{content_hash}",
                    max_bandwidth_mbps=500,
                ),
            )
            assert inventory.provider_id == provider_node_id

            request = await transfer_service.create_request(
                TransferRequestCreate(consumer_id=consumer_node_id, content_hash=content_hash)
            )
            assert request.status == "planned"

            plan = await transfer_service.create_download_plan(request.request_id)
            assert plan.strategy == "single_provider"
            assert provider_node_id in plan.selected_providers_json

            worker_id = f"smoke-{consumer_node_id}"
            await transfer_service.claim_plan(plan.plan_id, worker_id=worker_id)
            success_metadata = await complete_plan_for_success(
                transfer_service,
                plan,
                worker_id=worker_id,
            )
            report = await transfer_service.create_report(
                plan.plan_id,
                TransferReportCreate(
                    plan_id=plan.plan_id,
                    participant_id=consumer_node_id,
                    bytes_transferred=4096,
                    duration_ms=100,
                    avg_mbps=0.32,
                    success=True,
                    metadata_json=success_metadata,
                ),
            )
            assert report.success is True

            deleted = await node_service.delete_node(node_id)
            assert deleted is True
            print("core_flow_ok")
        finally:
            await decision_repo.session.execute(
                decision_repo.model.__table__.delete().where(decision_repo.model.ingress_path == ingress_path)
            )
            await ingress_repo.session.execute(
                ingress_repo.model.__table__.delete().where(ingress_repo.model.ingress_id == ingress_id)
            )
            await report_repo.session.execute(
                report_repo.model.__table__.delete().where(report_repo.model.plan_id == plan.plan_id)
            ) if "plan" in locals() else None
            await plan_repo.session.execute(
                plan_repo.model.__table__.delete().where(plan_repo.model.request_id == request.request_id)
            ) if "request" in locals() else None
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.content_hash == content_hash)
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(
                    event_repo.model.source.in_([node_id, rejected_node_id, provider_node_id, consumer_node_id])
                )
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(
                    node_repo.model.node_id.in_([node_id, rejected_node_id, provider_node_id, consumer_node_id])
                )
            )
            await session.commit()

    await engine.dispose()


async def auth_check() -> None:
    from fastapi import HTTPException

    from app.core.auth import authenticate_api_key, authenticate_node_api_key

    try:
        await authenticate_api_key(None)
    except HTTPException as exc:
        assert exc.status_code == 401
    assert await authenticate_api_key("admin-smoke") is True
    assert await authenticate_node_api_key("node-smoke") is True
    try:
        await authenticate_node_api_key("admin-smoke")
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("admin API keys must not authorize legacy node registration")


if __name__ == "__main__":
    asyncio.run(main())
    if settings.api.api_keys and settings.api.node_api_keys:
        asyncio.run(auth_check())
