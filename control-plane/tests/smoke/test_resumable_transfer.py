"""Database smoke check for size-aware plans, leases, and chunk recovery."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate
from app.models.transfer import TransferChunkProgressCreate, TransferReportCreate, TransferRequestCreate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import (
    DownloadPlanRepository,
    TransferChunkRepository,
    TransferReportRepository,
    TransferRequestRepository,
)
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, TransferService, activate_data_plane


MIB = 1024 * 1024


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    consumer_id = f"resume-consumer-{suffix}"
    provider_ids = [f"resume-provider-{index}-{suffix}" for index in range(3)]
    node_ids = [consumer_id, *provider_ids]
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        reputation_repo = ProviderReputationRepository(session)
        request_repo = TransferRequestRepository(session)
        plan_repo = DownloadPlanRepository(session)
        chunk_repo = TransferChunkRepository(session)
        report_repo = TransferReportRepository(session)
        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo)
        transfer_service = TransferService(
            request_repo,
            plan_repo,
            report_repo,
            manifest_repo,
            inventory_repo,
            node_repo,
            reputation_repo=reputation_repo,
            chunk_repo=chunk_repo,
        )

        try:
            await node_service.register_node(
                NodeCreate(name="resumable consumer", node_id=consumer_id, region="LOCAL")
            )
            await node_service.approve_node(consumer_id)
            for index, provider_id in enumerate(provider_ids):
                await node_service.register_node(
                    NodeCreate(
                        name=f"resumable provider {index}",
                        node_id=provider_id,
                        ip_address=f"127.0.1.{index + 1}",
                        region="LOCAL",
                        roles="provider",
                        capabilities="http_range",
                    )
                )
                await node_service.approve_node(provider_id)

            await activate_data_plane(
                session,
                provider_ids=provider_ids,
                consumer_ids=[consumer_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=96 * MIB,
                    file_name="resumable.bin",
                    chunk_size=4 * MIB,
                    chunk_hashes_json=json.dumps([f"{index:064x}" for index in range(24)]),
                    created_by=provider_ids[0],
                )
            )
            for index, provider_id in enumerate(provider_ids):
                await file_service.declare_inventory(
                    provider_id,
                    ProviderInventoryCreate(
                        provider_id=provider_id,
                        content_hash=content_hash,
                        endpoint_hint=f"https://{provider_id}.example.test:18080/agent/files/{content_hash}",
                        protocols="http_range",
                        max_bandwidth_mbps=1000 - index * 100,
                    ),
                )

            request_payload = TransferRequestCreate(
                consumer_id=consumer_id,
                content_hash=content_hash,
                requested_offset=8 * MIB,
                requested_length=72 * MIB,
                max_parallelism=3,
                idempotency_key=f"resume-{suffix}",
            )
            request = await transfer_service.create_request(request_payload, auto_plan=False)
            duplicate = await transfer_service.create_request(request_payload, auto_plan=True)
            assert duplicate.request_id == request.request_id

            preview = await transfer_service.preview_download_plan(request.request_id)
            assert preview.strategy == "multi_provider_range"
            assert preview.requested_offset == 8 * MIB
            assert preview.requested_length == 72 * MIB
            assert preview.chunk_count == 18
            # The default rate policy deliberately serializes aggregate
            # multi-Provider execution until that path has real production
            # concurrency evidence.  The request value remains an upper
            # bound; it must not bypass the persisted aggregate allocation.
            assert preview.parallelism == 1
            assert set(preview.provider_ids) == set(provider_ids)

            plan = await transfer_service.create_download_plan(request.request_id)
            assert plan.strategy == "multi_provider_range"
            assert plan.requested_length == 72 * MIB
            assert plan.parallelism == 1
            # Provider capabilities must not exist before a consumer claims
            # the plan and re-passes the authoritative access gate.
            assert json.loads(plan.auth_tokens_json or "{}") == {}

            chunks = await chunk_repo.list_for_plan(plan.plan_id)
            assert len(chunks) == 18
            assert {chunk.provider_id for chunk in chunks} == set(provider_ids)
            assert sum(chunk.length for chunk in chunks) == 72 * MIB

            claimed = await transfer_service.claim_plan(plan.plan_id, worker_id="worker-a", lease_seconds=60)
            assert claimed.status == "running"
            assert len(json.loads(claimed.auth_tokens_json or "{}")) == 3
            try:
                await transfer_service.claim_plan(plan.plan_id, worker_id="worker-b", lease_seconds=60)
                raise AssertionError("a second worker unexpectedly acquired the active lease")
            except RuntimeError:
                pass

            first = chunks[0]
            first_provider_id = first.provider_id
            await transfer_service.update_chunk_progress(
                plan.plan_id,
                first.chunk_id,
                TransferChunkProgressCreate(
                    worker_id="worker-a",
                    bytes_completed=1024,
                    status="in_progress",
                    attempt_scope="chunk",
                    attempt_id="attempt-in-progress-0001",
                    provider_id=first_provider_id,
                ),
            )
            failed_over = await transfer_service.update_chunk_progress(
                plan.plan_id,
                first.chunk_id,
                TransferChunkProgressCreate(
                    worker_id="worker-a",
                    bytes_completed=0,
                    status="failed",
                    attempt_scope="provider",
                    attempt_id="attempt-provider-failed-0001",
                    provider_id=first_provider_id,
                    error_code="connection_reset",
                ),
            )
            assert failed_over.status == "pending"
            assert failed_over.provider_id != first_provider_id
            assert failed_over.bytes_completed == 1024

            paused = await transfer_service.apply_plan_action(plan.plan_id, "pause")
            assert paused.status == "paused"
            resumed = await transfer_service.apply_plan_action(plan.plan_id, "resume")
            assert resumed.status == "active"
            await transfer_service.claim_plan(plan.plan_id, worker_id="worker-a", lease_seconds=60)

            chunks = await chunk_repo.list_for_plan(plan.plan_id)
            for chunk in chunks:
                await transfer_service.update_chunk_progress(
                    plan.plan_id,
                    chunk.chunk_id,
                    TransferChunkProgressCreate(
                        worker_id="worker-a",
                        bytes_completed=chunk.length,
                        status="completed",
                        attempt_scope="chunk",
                        attempt_id=f"attempt-completed-{chunk.ordinal:04d}",
                        provider_id=chunk.provider_id,
                        endpoint_candidate_index=0,
                    ),
                )

            verifying = await plan_repo.get_by_plan_id(plan.plan_id)
            assert verifying is not None and verifying.status == "running"
            assert verifying.progress_bytes == 72 * MIB
            await transfer_service.create_report(
                plan.plan_id,
                TransferReportCreate(
                    plan_id=plan.plan_id,
                    participant_id=consumer_id,
                    bytes_transferred=72 * MIB,
                    success=True,
                    metadata_json=json.dumps(
                        {
                            "content_hash": content_hash,
                            "full_hash_verified": False,
                            "partial_range": True,
                            "verification": "chunk_hashes",
                            "verified_chunk_count": len(chunks),
                            "chunk_count": len(chunks),
                            "range": {
                                "offset": 8 * MIB,
                                "length": 72 * MIB,
                                "total_bytes": 96 * MIB,
                            },
                            "providers_used": {
                                chunk.chunk_id: chunk.provider_id for chunk in chunks
                            },
                        }
                    ),
                ),
            )
            completed = await plan_repo.get_by_plan_id(plan.plan_id)
            completed_request = await request_repo.get_by_request_id(request.request_id)
            assert completed is not None and completed.status == "completed"
            assert completed.completed_at is not None
            assert completed_request is not None and completed_request.status == "completed"
            print("resumable_transfer_ok")
        finally:
            if "request" in locals():
                plan_ids = [
                    plan_row.plan_id
                    for plan_row in await plan_repo.list_for_request(request.request_id, limit=20)
                ]
                if plan_ids:
                    await chunk_repo.session.execute(
                        chunk_repo.model.__table__.delete().where(chunk_repo.model.plan_id.in_(plan_ids))
                    )
                await plan_repo.session.execute(
                    plan_repo.model.__table__.delete().where(plan_repo.model.request_id == request.request_id)
                )
            await request_repo.session.execute(
                request_repo.model.__table__.delete().where(request_repo.model.content_hash == content_hash)
            )
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await reputation_repo.session.execute(
                reputation_repo.model.__table__.delete().where(reputation_repo.model.provider_id.in_(provider_ids))
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source.in_(node_ids))
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(node_repo.model.node_id.in_(node_ids))
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
