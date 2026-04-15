"""
Background workers for cleanup, health monitoring, and ingress refresh.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import async_session_factory
from app.core.enums import NodeStatus, EventType, EventSeverity
from app.repositories.node_repo import NodeRepository
from app.repositories.decision_repo import DecisionRepository
from app.repositories.event_repo import EventRepository
from app.repositories.ingress_repo import IngressRepository
from app.services.ingress_service import IngressService

logger = logging.getLogger(__name__)


class CleanupWorker:
    """Periodic cleanup of expired data."""

    def __init__(self, interval_seconds: int = 3600):
        self.interval = interval_seconds
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self):
        """Start the cleanup worker."""
        self._running = True
        self._task = asyncio.create_task(self._run())
        logger.info("Cleanup worker started")

    async def stop(self):
        """Stop the cleanup worker."""
        self._running = False
        if self._task:
            self._task.cancel()
        logger.info("Cleanup worker stopped")

    async def _run(self):
        while self._running:
            try:
                await self._cleanup()
            except Exception as e:
                logger.error(f"Cleanup failed: {e}")
            await asyncio.sleep(self.interval)

    async def _cleanup(self):
        async with async_session_factory() as session:
            # Cleanup expired ingresses
            ingress_repo = IngressRepository(session)
            expired_ingress = await ingress_repo.cleanup_expired()
            if expired_ingress:
                logger.info(f"Cleaned up {expired_ingress} expired ingresses")

            # Cleanup expired decisions
            decision_repo = DecisionRepository(session)
            expired_decisions = await decision_repo.cleanup_expired()
            if expired_decisions:
                logger.info(f"Cleaned up {expired_decisions} expired decisions")

            # Cleanup old events
            event_repo = EventRepository(session)
            deleted_events = await event_repo.cleanup_old(settings.cleanup.event_retention_days)
            if deleted_events:
                logger.info(f"Cleaned up {deleted_events} old events")

            await session.commit()


class HealthMonitor:
    """Monitor node health and mark offline nodes."""

    def __init__(self, interval_seconds: int = 30, timeout_seconds: int = 45):
        self.interval = interval_seconds
        self.timeout = timeout_seconds
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self):
        """Start the health monitor."""
        self._running = True
        self._task = asyncio.create_task(self._run())
        logger.info("Health monitor started")

    async def stop(self):
        """Stop the health monitor."""
        self._running = False
        if self._task:
            self._task.cancel()
        logger.info("Health monitor stopped")

    async def _run(self):
        while self._running:
            try:
                await self._check_health()
            except Exception as e:
                logger.error(f"Health check failed: {e}")
            await asyncio.sleep(self.interval)

    async def _check_health(self):
        cutoff = datetime.utcnow() - timedelta(seconds=self.timeout)
        async with async_session_factory() as session:
            node_repo = NodeRepository(session)
            event_repo = EventRepository(session)

            # Get all nodes that should be active
            nodes = await node_repo.list()
            for node in nodes:
                if node.status == NodeStatus.MAINTENANCE:
                    continue

                if node.last_heartbeat_at and node.last_heartbeat_at < cutoff:
                    # Node hasn't sent heartbeat in timeout period
                    if node.status != NodeStatus.OFFLINE:
                        await node_repo.update_status(node.node_id, NodeStatus.OFFLINE)
                        await event_repo.create(
                            event_id=f"evt_{datetime.utcnow().timestamp()}_{node.node_id}",
                            event_type=EventType.NODE_DOWN,
                            source=node.node_id,
                            severity=EventSeverity.CRITICAL.value,
                            payload_json=f"Node {node.node_id} marked offline: no heartbeat since {node.last_heartbeat_at}",
                        )
                        logger.warning(f"Node {node.node_id} marked offline")

            await session.commit()


class IngressRefreshWorker:
    """Periodically refresh published ingresses before expiration."""

    def __init__(self, interval_seconds: int = 60):
        self.interval = interval_seconds
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self):
        """Start the ingress refresh worker."""
        self._running = True
        self._task = asyncio.create_task(self._run())
        logger.info("Ingress refresh worker started")

    async def stop(self):
        """Stop the ingress refresh worker."""
        self._running = False
        if self._task:
            self._task.cancel()
        logger.info("Ingress refresh worker stopped")

    async def _run(self):
        while self._running:
            try:
                await self._refresh_ingresses()
            except Exception as e:
                logger.error(f"Ingress refresh failed: {e}")
            await asyncio.sleep(self.interval)

    async def _refresh_ingresses(self):
        """Refresh ingresses that are about to expire."""
        async with async_session_factory() as session:
            ingress_repo = IngressRepository(session)
            node_repo = NodeRepository(session)
            event_repo = EventRepository(session)
            ingress_service = IngressService(ingress_repo, node_repo, event_repo)

            # Get all published ingresses
            published = await ingress_repo.list_published()
            for ingress in published:
                if ingress.expires_at:
                    # Refresh if less than 30 seconds until expiration
                    time_left = (ingress.expires_at - datetime.utcnow()).total_seconds()
                    if time_left < 30:
                        # Republish with new TTL
                        new_expires = datetime.utcnow() + timedelta(seconds=ingress.ttl_seconds)
                        await ingress_repo.update_by_ingress_id(
                            ingress.ingress_id,
                            {"expires_at": new_expires},
                        )
                        logger.debug(f"Refreshed ingress {ingress.path}")

            await session.commit()
