"""Explicit manifest-access fixture for legacy scheduler smoke scripts.

These scripts exercise transfer planning and persistence, not enterprise ACL
resolution.  Authorization itself has dedicated fail-closed tests.  Keep the
test override at the constructor boundary so production settings and services
never gain a bypass switch.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from app.models.data_plane import NodeDataPlaneStatusReport
from app.models.file import ProviderInventoryCreate
from app.models.network import NetworkIdentityORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.models.transfer import TransferChunkProgressCreate
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.services.data_plane_status_service import DataPlaneStatusService
from app.services.file_service import FileService as _FileService
from app.services.transfer_service import TransferService as _TransferService


_SMOKE_RELEASE_SHA256 = hashlib.sha256(
    b"vpsaggregation-database-smoke-data-plane"
).hexdigest()
_SMOKE_STORAGE_POOL_ID = "database-smoke-storage"


class _ApprovedManifestAccess:
    async def require_access(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def require_domain_membership(
        self, *_args: Any, **_kwargs: Any
    ) -> None:
        return None


class _SmokeFileService(_FileService):
    """Exercise production inventory gates with fixture-owned runtime evidence."""

    async def declare_inventory(
        self,
        provider_id: str,
        payload: ProviderInventoryCreate,
        *,
        actor_node_id: str | None = None,
    ):
        generation = (
            payload.data_plane_sequence,
            payload.data_plane_release_sha256,
            payload.data_plane_process_id,
            payload.data_plane_process_started_at_unix,
        )
        if all(value is None for value in generation):
            status = await self.data_plane_status_service.repository.get(provider_id)
            if status is None:
                raise RuntimeError(
                    f"database smoke provider {provider_id} has no data-plane fixture"
                )
            payload = ProviderInventoryCreate(
                **payload.model_dump(exclude_none=True),
                data_plane_sequence=status.sequence,
                data_plane_release_sha256=status.release_sha256,
                data_plane_process_id=status.process_id,
                data_plane_process_started_at_unix=status.process_started_at_unix,
            )
        return await super().declare_inventory(
            provider_id,
            payload,
            actor_node_id=(
                provider_id if actor_node_id is None else actor_node_id
            ),
        )


def FileService(*args: Any, **kwargs: Any) -> _SmokeFileService:
    """Construct a file service with an explicit test-only ACL decision."""
    if "manifest_access_authorizer" in kwargs:
        raise ValueError("smoke ACL fixture must be the only manifest authorizer")
    kwargs["manifest_access_authorizer"] = _ApprovedManifestAccess()
    return _SmokeFileService(*args, **kwargs)


async def activate_data_plane(
    session: Any,
    *,
    provider_ids: list[str] | tuple[str, ...] = (),
    consumer_ids: list[str] | tuple[str, ...] = (),
) -> None:
    """Seed only the external authorities needed by scheduler smoke tests.

    The fixture deliberately uses the production data-plane service for the
    heartbeat and inventory verification steps.  It does not toggle a global
    compatibility flag or weaken a production authorization branch.
    """
    providers = tuple(sorted({str(value) for value in provider_ids}))
    consumers = tuple(sorted({str(value) for value in consumer_ids}))
    node_ids = tuple(sorted(set(providers) | set(consumers)))
    if not node_ids:
        return

    pool = await session.scalar(
        select(ResourcePoolORM).where(
            ResourcePoolORM.pool_id == _SMOKE_STORAGE_POOL_ID
        )
    )
    if pool is None:
        session.add(
            ResourcePoolORM(
                pool_id=_SMOKE_STORAGE_POOL_ID,
                name="Database smoke storage authority",
                pool_type="storage",
                enabled=True,
                scheduling_weight=100,
                metadata_json=json.dumps(
                    {"fixture": "database-smoke"}, separators=(",", ":")
                ),
            )
        )
        await session.flush()

    for provider_id in providers:
        member = await session.scalar(
            select(ResourcePoolMemberORM).where(
                ResourcePoolMemberORM.pool_id == _SMOKE_STORAGE_POOL_ID,
                ResourcePoolMemberORM.node_id == provider_id,
            )
        )
        if member is None:
            session.add(
                ResourcePoolMemberORM(
                    pool_id=_SMOKE_STORAGE_POOL_ID,
                    node_id=provider_id,
                    enabled=True,
                    allocation_ratio=1.0,
                    priority=0,
                    metadata_json=json.dumps(
                        {"fixture": "database-smoke"}, separators=(",", ":")
                    ),
                )
            )

    for node_id in node_ids:
        identity = await session.scalar(
            select(NetworkIdentityORM).where(
                NetworkIdentityORM.node_id == node_id,
                NetworkIdentityORM.provider == "headscale",
            )
        )
        if identity is None:
            digest = hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:32]
            peer_id = int(digest[:15], 16) + 1
            address_value = (int(digest[-8:], 16) % ((1 << 22) - 1)) + 1
            overlay_address = (
                f"100.{64 + ((address_value >> 16) & 0x3f)}."
                f"{(address_value >> 8) & 0xff}.{address_value & 0xff}"
            )
            now = datetime.utcnow()
            session.add(
                NetworkIdentityORM(
                    identity_id=f"smoke-identity-{digest}",
                    node_id=node_id,
                    provider="headscale",
                    provider_node_id=str(peer_id),
                    addresses_json=json.dumps([overlay_address], separators=(",", ":")),
                    state="bound",
                    bound_at=now,
                    last_seen_at=now,
                    metadata_json=json.dumps(
                        {"fixture": "database-smoke"}, separators=(",", ":")
                    ),
                )
            )
    await session.flush()

    repository = DataPlaneStatusRepository(session)
    service = DataPlaneStatusService(repository)
    now = datetime.utcnow().replace(microsecond=0)
    started_at = int((now - timedelta(seconds=1)).replace(
        tzinfo=timezone.utc
    ).timestamp())
    for node_id in node_ids:
        modes: list[str] = []
        if node_id in providers:
            modes.append("provider")
        if node_id in consumers:
            modes.append("consumer")
        process_id = int(
            hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:7], 16
        ) + 1
        await service.receive(
            node_id,
            NodeDataPlaneStatusReport(
                sequence=1,
                release_sha256=_SMOKE_RELEASE_SHA256,
                process_id=process_id,
                process_started_at_unix=started_at,
                observed_at_unix=int(
                    now.replace(tzinfo=timezone.utc).timestamp()
                ),
                modes=modes,
                reported_up=True,
                provider_status=("healthy" if "provider" in modes else "disabled"),
                consumer_status=("healthy" if "consumer" in modes else "disabled"),
                promotion_status="disabled",
            ),
            now=now,
        )


async def complete_plan_for_success(
    transfer_service: _TransferService,
    plan: Any,
    *,
    worker_id: str,
) -> str:
    """Complete every durable chunk and return exact success evidence."""
    chunks = await transfer_service.chunk_repo.list_for_plan(plan.plan_id)
    if not chunks:
        raise RuntimeError("database smoke plan has no durable chunks")
    for chunk in chunks:
        await transfer_service.update_chunk_progress(
            plan.plan_id,
            chunk.chunk_id,
            TransferChunkProgressCreate(
                worker_id=worker_id,
                bytes_completed=chunk.length,
                status="completed",
                attempt_scope="chunk",
                attempt_id=f"smoke-completed-{chunk.ordinal:04d}-{chunk.chunk_id}",
                provider_id=chunk.provider_id,
                endpoint_candidate_index=0,
            ),
        )
    if plan.requested_offset != 0 or plan.requested_length != plan.total_bytes:
        raise RuntimeError("database smoke success helper requires a full-file plan")
    return json.dumps(
        {
            "content_hash": plan.content_hash,
            "actual_hash": plan.content_hash,
            "full_hash_verified": True,
            "partial_range": False,
            "verification": "full_hash",
            "verified_chunk_count": 0,
            "chunk_count": len(chunks),
            "range": {
                "offset": plan.requested_offset,
                "length": plan.requested_length,
                "total_bytes": plan.total_bytes,
            },
            "providers_used": {
                chunk.chunk_id: chunk.provider_id for chunk in chunks
            },
        },
        separators=(",", ":"),
    )

def TransferService(*args: Any, **kwargs: Any) -> _TransferService:
    """Construct a transfer service with an explicit test-only ACL decision."""
    if "manifest_access_authorizer" in kwargs:
        raise ValueError("smoke ACL fixture must be the only manifest authorizer")
    kwargs["manifest_access_authorizer"] = _ApprovedManifestAccess()
    return _TransferService(*args, **kwargs)
