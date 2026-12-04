"""
Ingress service for publishing and managing ingress configurations.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import List, Optional

from app.core.config import settings
from app.core.enums import IngressStatus, EventType, EventSeverity, NodeStatus
from app.models.ingress import IngressORM, IngressCreate, IngressResponse
from app.repositories.ingress_repo import IngressRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.event_repo import EventRepository


class IngressService:
    """Service for ingress management."""

    def __init__(
        self,
        ingress_repo: IngressRepository,
        node_repo: NodeRepository,
        event_repo: EventRepository,
    ):
        self.ingress_repo = ingress_repo
        self.node_repo = node_repo
        self.event_repo = event_repo

    async def create_ingress(self, ingress_data: IngressCreate) -> IngressResponse:
        """Create a new ingress configuration."""
        existing = await self.ingress_repo.get_by_path(ingress_data.path)
        if existing:
            raise ValueError(f"Ingress for path {ingress_data.path} already exists")

        expires_at = datetime.utcnow() + timedelta(seconds=ingress_data.ttl_seconds)

        orm_ingress = await self.ingress_repo.create(
            ingress_id=ingress_data.ingress_id,
            path=ingress_data.path,
            target_node_id=ingress_data.target_node_id,
            priority=ingress_data.priority,
            ttl_seconds=ingress_data.ttl_seconds,
            metadata_json=ingress_data.metadata_json,
            status=IngressStatus.PENDING,
            expires_at=expires_at,
        )

        await self._log_event(
            EventType.INGRESS_UPDATE,
            EventSeverity.INFO,
            "ingress_service",
            f"Ingress created: {ingress_data.path} -> {ingress_data.target_node_id}",
        )

        return self._to_response(orm_ingress)

    async def publish_ingress(self, ingress_id: str) -> Optional[IngressResponse]:
        """Publish an ingress configuration."""
        ingress = await self.ingress_repo.get_by_ingress_id(ingress_id)
        if not ingress:
            return None

        self._ensure_publishable_node(await self.node_repo.get_by_node_id(ingress.target_node_id), ingress.target_node_id)

        updated = await self.ingress_repo.publish(
            ingress_id=ingress_id,
            target_node_id=ingress.target_node_id,
            ttl_seconds=ingress.ttl_seconds,
        )

        await self._log_event(
            EventType.INGRESS_UPDATE,
            EventSeverity.INFO,
            "ingress_service",
            f"Ingress published: {ingress.path} -> {ingress.target_node_id}",
        )

        return self._to_response(updated) if updated else None

    async def get_active_ingress(self, path: str) -> Optional[IngressResponse]:
        """Get active (non-expired) ingress for a path."""
        ingress = await self.ingress_repo.get_by_path(path)
        if ingress and ingress.expires_at and ingress.expires_at > datetime.utcnow():
            return self._to_response(ingress)
        return None

    async def list_published(self) -> List[IngressResponse]:
        """List all published ingresses."""
        ingresses = await self.ingress_repo.list_published()
        return [self._to_response(i) for i in ingresses]

    async def rotate_ingress(self, path: str, new_target_node_id: str) -> Optional[IngressResponse]:
        """Rotate ingress to a new target node."""
        existing = await self.ingress_repo.get_by_path(path)
        if not existing:
            raise ValueError(f"Ingress for path {path} not found")

        self._ensure_publishable_node(await self.node_repo.get_by_node_id(new_target_node_id), new_target_node_id)

        # Update target and reset TTL
        expires_at = datetime.utcnow() + timedelta(seconds=existing.ttl_seconds)
        updated = await self.ingress_repo.update_by_ingress_id(
            existing.ingress_id,
            {
                "target_node_id": new_target_node_id,
                "expires_at": expires_at,
                "status": IngressStatus.PUBLISHED,
            },
        )

        await self._log_event(
            EventType.INGRESS_ROTATED,
            EventSeverity.INFO,
            "ingress_service",
            f"Ingress rotated: {path} -> {new_target_node_id}",
        )

        return self._to_response(updated) if updated else None


    def _ensure_publishable_node(self, node, node_id: str) -> None:
        status = node.status.value if node and hasattr(node.status, "value") else str(node.status) if node else None
        if status not in {NodeStatus.HEALTHY.value, NodeStatus.ENABLED.value}:
            raise ValueError(f"Target node {node_id} is not eligible for ingress")

    async def cleanup_expired(self) -> int:
        """Clean up expired ingresses."""
        count = await self.ingress_repo.cleanup_expired()
        if count > 0:
            await self._log_event(
                EventType.CLEANUP_RUN,
                EventSeverity.INFO,
                "ingress_service",
                f"Cleaned up {count} expired ingresses",
            )
        return count

    async def _log_event(self, event_type: EventType, severity: EventSeverity, source: str, message: str):
        """Log an event."""
        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        await self.event_repo.create(
            event_id=event_id,
            event_type=event_type,
            source=source,
            severity=severity.value,
            payload_json=message,
        )

    def _to_response(self, orm_ingress: IngressORM) -> IngressResponse:
        """Convert ORM to response schema."""
        return IngressResponse(
            id=orm_ingress.id,
            ingress_id=orm_ingress.ingress_id,
            path=orm_ingress.path,
            target_node_id=orm_ingress.target_node_id,
            priority=orm_ingress.priority,
            ttl_seconds=orm_ingress.ttl_seconds,
            metadata_json=orm_ingress.metadata_json,
            status=orm_ingress.status,
            created_at=orm_ingress.created_at,
            updated_at=orm_ingress.updated_at,
            expires_at=orm_ingress.expires_at,
        )
