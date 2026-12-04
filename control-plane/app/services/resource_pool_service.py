"""Application service for resource pools, memberships, and node capabilities."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.core.node_egress_policy import node_egress_rejection, node_roles
from app.models.node import NodeORM
from app.models.resource_pool import (
    NodeCapabilityORM,
    NodeCapabilityResponse,
    NodeCapabilityUpsert,
    ResourcePoolCreate,
    ResourcePoolMemberORM,
    ResourcePoolMemberResponse,
    ResourcePoolMemberUpsert,
    ResourcePoolORM,
    ResourcePoolResponse,
    ResourcePoolType,
    ResourcePoolUpdate,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.resource_pool_repo import (
    NodeCapabilityRepository,
    ResourcePoolMemberRepository,
    ResourcePoolRepository,
)


class ResourcePoolNotFoundError(LookupError):
    pass


class NodeNotFoundError(LookupError):
    pass


class NodePoolPolicyError(ValueError):
    pass


class ResourcePoolService:
    def __init__(
        self,
        pool_repo: ResourcePoolRepository,
        member_repo: ResourcePoolMemberRepository,
        capability_repo: NodeCapabilityRepository,
        node_repo: NodeRepository,
    ) -> None:
        self.pool_repo = pool_repo
        self.member_repo = member_repo
        self.capability_repo = capability_repo
        self.node_repo = node_repo

    async def create_pool(self, payload: ResourcePoolCreate) -> ResourcePoolResponse:
        if await self.pool_repo.get_by_name(payload.name):
            raise ValueError(f"Resource pool name {payload.name!r} already exists")

        pool_id = await self._new_pool_id()
        pool = await self.pool_repo.create(
            pool_id=pool_id,
            name=payload.name,
            pool_type=payload.pool_type.value,
            description=payload.description,
            enabled=payload.enabled,
            scheduling_weight=payload.scheduling_weight,
            metadata_json=_encode_json(payload.metadata),
        )
        return self._pool_response(pool)

    async def list_pools(
        self,
        *,
        pool_type: Optional[ResourcePoolType] = None,
        enabled: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ResourcePoolResponse]:
        pools = await self.pool_repo.list_pools(
            pool_type=pool_type.value if pool_type else None,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
        return [self._pool_response(pool) for pool in pools]

    async def get_pool(self, pool_id: str) -> Optional[ResourcePoolResponse]:
        pool = await self.pool_repo.get_by_pool_id(pool_id)
        return self._pool_response(pool) if pool else None

    async def update_pool(
        self,
        pool_id: str,
        payload: ResourcePoolUpdate,
    ) -> Optional[ResourcePoolResponse]:
        current = await self.pool_repo.get_by_pool_id(pool_id)
        if current is None:
            return None

        values = payload.model_dump(exclude_unset=True)
        if "name" in values:
            duplicate = await self.pool_repo.get_by_name(values["name"])
            if duplicate is not None and duplicate.pool_id != pool_id:
                raise ValueError(f"Resource pool name {values['name']!r} already exists")
        if "pool_type" in values and values["pool_type"] is not None:
            values["pool_type"] = values["pool_type"].value
        pool_type = values.get("pool_type", current.pool_type)
        if values.get("enabled", current.enabled) and (
            pool_type != current.pool_type or not current.enabled
        ):
            # Check every enabled member when the target pool becomes schedulable.
            offset = 0
            while members := await self.member_repo.list_members(pool_id, enabled=True, limit=500, offset=offset):
                nodes = await self.node_repo.get_many({member.node_id for member in members})
                for member in members:
                    self._check_node_policy(nodes[member.node_id], pool_type)
                offset += len(members)
        if "metadata" in values:
            values["metadata_json"] = _encode_json(values.pop("metadata") or {})
        if not values:
            return self._pool_response(current)

        updated = await self.pool_repo.update_by_pool_id(pool_id, values)
        return self._pool_response(updated) if updated else None

    async def delete_pool(self, pool_id: str) -> bool:
        return await self.pool_repo.delete_by_pool_id(pool_id)

    async def list_members(
        self,
        pool_id: str,
        *,
        enabled: Optional[bool] = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[ResourcePoolMemberResponse]:
        await self._require_pool(pool_id)
        members = await self.member_repo.list_members(
            pool_id,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
        return [self._member_response(member) for member in members]

    async def upsert_member(
        self,
        pool_id: str,
        node_id: str,
        payload: ResourcePoolMemberUpsert,
    ) -> ResourcePoolMemberResponse:
        pool = await self._require_pool(pool_id)
        node = await self._require_node(node_id)
        if payload.enabled:
            self._check_node_policy(node, pool.pool_type)
        member = await self.member_repo.upsert(
            pool_id,
            node_id,
            {
                "priority": payload.priority,
                "allocation_ratio": payload.allocation_ratio,
                "enabled": payload.enabled,
                "metadata_json": _encode_json(payload.metadata),
            },
        )
        return self._member_response(member)

    async def remove_member(self, pool_id: str, node_id: str) -> bool:
        await self._require_pool(pool_id)
        return await self.member_repo.remove(pool_id, node_id)

    async def list_capabilities(
        self,
        node_id: str,
        *,
        capability_type: Optional[ResourcePoolType] = None,
        enabled: Optional[bool] = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[NodeCapabilityResponse]:
        await self._require_node(node_id)
        capabilities = await self.capability_repo.list_capabilities(
            node_id,
            capability_type=capability_type.value if capability_type else None,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
        return [self._capability_response(capability) for capability in capabilities]

    async def upsert_capability(
        self,
        node_id: str,
        capability_type: ResourcePoolType,
        capability_key: str,
        payload: NodeCapabilityUpsert,
    ) -> NodeCapabilityResponse:
        node = await self._require_node(node_id)
        if payload.enabled:
            self._check_node_policy(node, capability_type.value)
        capability = await self.capability_repo.upsert(
            node_id,
            capability_type.value,
            capability_key,
            {
                "capacity_value": payload.capacity_value,
                "available_value": payload.available_value,
                "unit": payload.unit,
                "enabled": payload.enabled,
                "source": payload.source,
                "attributes_json": _encode_json(payload.attributes),
                "observed_at": _naive_utc(payload.observed_at),
            },
        )
        return self._capability_response(capability)

    @staticmethod
    def _check_node_policy(node: NodeORM, pool_type: str) -> None:
        if pool_type == ResourcePoolType.EGRESS.value and (reason := node_egress_rejection(node)):
            raise NodePoolPolicyError(reason)
        if pool_type in {ResourcePoolType.STORAGE.value, ResourcePoolType.COMPUTE.value} and "data" in node_roles(node):
            raise NodePoolPolicyError("data_node_resource_forbidden")

    async def remove_capability(
        self,
        node_id: str,
        capability_type: ResourcePoolType,
        capability_key: str,
    ) -> bool:
        await self._require_node(node_id)
        return await self.capability_repo.remove(node_id, capability_type.value, capability_key)

    async def _new_pool_id(self) -> str:
        while True:
            pool_id = f"pool_{uuid.uuid4().hex[:16]}"
            if await self.pool_repo.get_by_pool_id(pool_id) is None:
                return pool_id

    async def _require_pool(self, pool_id: str) -> ResourcePoolORM:
        pool = await self.pool_repo.get_by_pool_id(pool_id)
        if pool is None:
            raise ResourcePoolNotFoundError(f"Resource pool {pool_id} not found")
        return pool

    async def _require_node(self, node_id: str) -> NodeORM:
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            raise NodeNotFoundError(f"Node {node_id} not found")
        return node

    def _pool_response(self, pool: ResourcePoolORM) -> ResourcePoolResponse:
        return ResourcePoolResponse(
            id=pool.id,
            pool_id=pool.pool_id,
            name=pool.name,
            pool_type=ResourcePoolType(pool.pool_type),
            description=pool.description,
            enabled=pool.enabled,
            scheduling_weight=pool.scheduling_weight,
            metadata=_decode_json_object(pool.metadata_json),
            created_at=pool.created_at,
            updated_at=pool.updated_at,
        )

    def _member_response(self, member: ResourcePoolMemberORM) -> ResourcePoolMemberResponse:
        return ResourcePoolMemberResponse(
            id=member.id,
            pool_id=member.pool_id,
            node_id=member.node_id,
            priority=member.priority,
            allocation_ratio=member.allocation_ratio,
            enabled=member.enabled,
            metadata=_decode_json_object(member.metadata_json),
            created_at=member.created_at,
            updated_at=member.updated_at,
        )

    def _capability_response(self, capability: NodeCapabilityORM) -> NodeCapabilityResponse:
        return NodeCapabilityResponse(
            id=capability.id,
            node_id=capability.node_id,
            capability_type=ResourcePoolType(capability.capability_type),
            capability_key=capability.capability_key,
            capacity_value=capability.capacity_value,
            available_value=capability.available_value,
            unit=capability.unit,
            enabled=capability.enabled,
            source=capability.source,
            attributes=_decode_json_object(capability.attributes_json),
            observed_at=capability.observed_at,
            created_at=capability.created_at,
            updated_at=capability.updated_at,
        )


def _encode_json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _decode_json_object(value: Optional[str]) -> dict[str, Any]:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)
