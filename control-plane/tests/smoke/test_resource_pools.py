"""Database smoke check for resource pools and structured node capabilities."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

from sqlalchemy import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.core.enums import NodeStatus
from app.models.node import NodeORM
from app.models.resource_pool import (
    NodeCapabilityORM,
    NodeCapabilityUpsert,
    ResourcePoolCreate,
    ResourcePoolMemberORM,
    ResourcePoolMemberUpsert,
    ResourcePoolORM,
    ResourcePoolType,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.resource_pool_repo import (
    NodeCapabilityRepository,
    ResourcePoolMemberRepository,
    ResourcePoolRepository,
)
from app.services.resource_pool_service import ResourcePoolService


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    node_id = f"resource-pool-smoke-{suffix}"
    pool_name = f"Resource pool smoke {suffix}"
    pool_id = None

    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        pool_repo = ResourcePoolRepository(session)
        member_repo = ResourcePoolMemberRepository(session)
        capability_repo = NodeCapabilityRepository(session)
        service = ResourcePoolService(pool_repo, member_repo, capability_repo, node_repo)

        try:
            await node_repo.create(
                node_id=node_id,
                name=pool_name,
                ip_address="127.0.0.1",
                region="LOCAL",
                status=NodeStatus.ACTIVE,
                roles="provider,relay",
                capabilities="http_range,chunked_transfer",
                tags="legacy-smoke",
            )
            pool = await service.create_pool(
                ResourcePoolCreate(
                    name=pool_name,
                    pool_type=ResourcePoolType.RELAY,
                    metadata={"region": "LOCAL"},
                )
            )
            pool_id = pool.pool_id

            await service.upsert_member(
                pool_id,
                node_id,
                ResourcePoolMemberUpsert(priority=10, allocation_ratio=0.25),
            )
            member = await service.upsert_member(
                pool_id,
                node_id,
                ResourcePoolMemberUpsert(priority=50, allocation_ratio=0.5),
            )
            assert member.priority == 50
            assert len(await member_repo.list_members(pool_id)) == 1

            await service.upsert_capability(
                node_id,
                ResourcePoolType.RELAY,
                "wireguard",
                NodeCapabilityUpsert(source="agent", attributes={"reachable": True}),
            )
            capability = await service.upsert_capability(
                node_id,
                ResourcePoolType.RELAY,
                "wireguard",
                NodeCapabilityUpsert(
                    source="agent",
                    attributes={"reachable": True, "private_address": "10.0.0.2"},
                ),
            )
            assert capability.attributes["private_address"] == "10.0.0.2"
            assert len(await capability_repo.list_capabilities(node_id)) == 1

            legacy_node = await node_repo.get_by_node_id(node_id)
            assert legacy_node is not None
            assert legacy_node.roles == "provider,relay"
            assert legacy_node.capabilities == "http_range,chunked_transfer"
            assert legacy_node.tags == "legacy-smoke"
            print("resource_pools_ok")
        finally:
            await session.execute(
                delete(NodeCapabilityORM).where(NodeCapabilityORM.node_id == node_id)
            )
            await session.execute(
                delete(ResourcePoolMemberORM).where(ResourcePoolMemberORM.node_id == node_id)
            )
            if pool_id is not None:
                await session.execute(
                    delete(ResourcePoolORM).where(ResourcePoolORM.pool_id == pool_id)
                )
            await session.execute(delete(NodeORM).where(NodeORM.node_id == node_id))
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
