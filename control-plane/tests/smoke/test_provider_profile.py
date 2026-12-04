"""Smoke check for provider profile service and API route helpers."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.api.routes.files import get_provider_profile as route_get_provider_profile
from app.api.routes.files import list_provider_profiles as route_list_provider_profiles
from app.core.db import async_session_factory, engine, init_db
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.node import NodeCreate, NodeHeartbeatUpdate
from app.repositories.event_repo import EventRepository
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.node_repo import NodeRepository
from app.services.node_service import NodeService
from manifest_access_fixture import FileService, activate_data_plane


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    provider_id = f"profile-provider-{suffix}"
    inventory_only_provider_id = f"profile-inventory-{suffix}"
    role_only_provider_id = f"profile-role-{suffix}"
    content_hash = f"sha256:{uuid.uuid4().hex}{uuid.uuid4().hex}"

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        event_repo = EventRepository(session)
        manifest_repo = FileManifestRepository(session)
        inventory_repo = ProviderInventoryRepository(session)
        reputation_repo = ProviderReputationRepository(session)

        node_service = NodeService(node_repo, event_repo)
        file_service = FileService(manifest_repo, inventory_repo, node_repo, reputation_repo)
        try:
            await node_service.register_node(
                NodeCreate(
                    name=provider_id,
                    node_id=provider_id,
                    ip_address="127.0.0.1",
                    region="LOCAL",
                    roles="provider",
                    capabilities="http_range",
                )
            )
            await node_service.register_node(
                NodeCreate(
                    name=inventory_only_provider_id,
                    node_id=inventory_only_provider_id,
                    ip_address="127.0.0.2",
                    region="LOCAL",
                    roles="provider",
                    capabilities="http_range",
                )
            )
            await node_service.register_node(
                NodeCreate(
                    name=role_only_provider_id,
                    node_id=role_only_provider_id,
                    ip_address="127.0.0.3",
                    region="LOCAL",
                    roles="provider",
                    capabilities="http_range",
                )
            )
            await node_service.approve_node(provider_id)
            await node_service.approve_node(inventory_only_provider_id)
            await node_service.approve_node(role_only_provider_id)
            await node_service.process_heartbeat(
                provider_id,
                NodeHeartbeatUpdate(
                    rtt_ms=12,
                    packet_loss_pct=0,
                    cpu_usage_pct=5,
                    memory_usage_pct=10,
                    free_bandwidth_mbps=700,
                    roles="provider",
                    capabilities="http_range",
                ),
            )
            await activate_data_plane(
                session,
                provider_ids=[provider_id, inventory_only_provider_id],
            )
            await file_service.upsert_manifest(
                FileManifestCreate(
                    content_hash=content_hash,
                    size_bytes=4096,
                    file_name="provider-profile.bin",
                    created_by=provider_id,
                )
            )
            await file_service.declare_inventory(
                provider_id,
                ProviderInventoryCreate(
                    content_hash=content_hash,
                    endpoint_hint=f"https://{provider_id}.example.test/agent/files/{content_hash}",
                ),
            )
            await file_service.declare_inventory(
                inventory_only_provider_id,
                ProviderInventoryCreate(
                    content_hash=content_hash,
                    endpoint_hint=f"https://{inventory_only_provider_id}.example.test/agent/files/{content_hash}",
                ),
            )
            await reputation_repo.mark_success(provider_id)
            await reputation_repo.mark_failure(provider_id)
            profile = await file_service.get_provider_profile(provider_id)
            assert profile is not None
            assert profile.provider_id == provider_id
            assert profile.inventory_count == 1
            assert profile.available_inventory_count == 1
            assert profile.success_count == 1
            assert profile.failure_count == 1
            assert profile.success_rate == 0.5
            assert profile.node_status in {"enabled", "healthy"}
            assert profile.region == "LOCAL"
            assert profile.rtt_ms == 12
            assert profile.free_bandwidth_mbps == 700
            assert 0 <= profile.reputation_score <= 1
            assert 0 <= profile.effective_reputation_score <= 1
            assert "success_rate=1/2" in profile.reason

            listed = await file_service.list_provider_profiles(limit=500)
            listed_ids = {item.provider_id for item in listed}
            assert provider_id in listed_ids
            assert inventory_only_provider_id in listed_ids
            assert role_only_provider_id in listed_ids

            inventory_only_profile = await file_service.get_provider_profile(inventory_only_provider_id)
            assert inventory_only_profile is not None
            assert inventory_only_profile.inventory_count == 1
            assert inventory_only_profile.success_rate is None

            role_only_profile = await file_service.get_provider_profile(role_only_provider_id)
            assert role_only_profile is not None
            assert role_only_profile.inventory_count == 0
            assert role_only_profile.success_rate is None

            route_profile = await route_get_provider_profile(provider_id, True, file_service)
            assert route_profile.provider_id == provider_id
            route_profiles = await route_list_provider_profiles(500, 0, True, file_service)
            route_profile_ids = {item.provider_id for item in route_profiles}
            assert provider_id in route_profile_ids
            assert inventory_only_provider_id in route_profile_ids
            assert role_only_provider_id in route_profile_ids
            print("provider_profile_ok")
        finally:
            await inventory_repo.session.execute(
                inventory_repo.model.__table__.delete().where(inventory_repo.model.content_hash == content_hash)
            )
            await reputation_repo.session.execute(
                reputation_repo.model.__table__.delete().where(reputation_repo.model.provider_id == provider_id)
            )
            await manifest_repo.session.execute(
                manifest_repo.model.__table__.delete().where(manifest_repo.model.content_hash == content_hash)
            )
            await event_repo.session.execute(
                event_repo.model.__table__.delete().where(event_repo.model.source == provider_id)
            )
            await node_repo.session.execute(
                node_repo.model.__table__.delete().where(
                    node_repo.model.node_id.in_([provider_id, inventory_only_provider_id, role_only_provider_id])
                )
            )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
