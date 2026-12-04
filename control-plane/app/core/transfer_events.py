"""In-process state-change event bus for Transfer / Route Kanban SSE push.

Design goals:
- Zero polling / zero DB queries while idle.
- Only notified on durable state transitions (request/plan/distribution status
  changes and chunk progress).  Chunk progress is coalesced per plan to at most
  one event per CHUNK_PROGRESS_INTERVAL_SECONDS, with a trailing event so the
  last change in a burst is never lost.
- Bounded per-actor and global subscriber counts to protect server resources.
- Emits sanitized metadata only (event kind, entity_id, sequence, timestamp);
  never carries credentials, tokens, or signed URLs.
"""
from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AsyncIterator, Optional


MAX_CONNECTIONS_PER_ACTOR = 4
MAX_GLOBAL_CONNECTIONS = 64
KEEPALIVE_SECONDS = 25.0
MAX_STREAM_LIFETIME_SECONDS = 1800.0
CHUNK_PROGRESS_INTERVAL_SECONDS = 1.0
MAX_COALESCED_ENTITIES = 1024


class StreamLimitExceededError(RuntimeError):
    """Raised when an actor or server exceeds concurrent SSE subscriber limits."""


@dataclass(frozen=True)
class TransferStateEvent:
    seq: int
    kind: str
    entity_id: Optional[str]
    at: str

    def to_sse(self) -> str:
        payload = json.dumps(
            {
                "seq": self.seq,
                "kind": self.kind,
                "entity_id": self.entity_id,
                "at": self.at,
            },
            separators=(",", ":"),
        )
        return f"id: {self.seq}\nevent: transfer_state\ndata: {payload}\n\n"


class TransferEventBus:
    """Lightweight asyncio pub/sub fan-out for transfer state changes."""

    def __init__(
        self,
        *,
        max_per_actor: int = MAX_CONNECTIONS_PER_ACTOR,
        max_global: int = MAX_GLOBAL_CONNECTIONS,
    ) -> None:
        self._max_per_actor = max_per_actor
        self._max_global = max_global
        self._seq = 0
        self._subscribers: dict[asyncio.Queue[TransferStateEvent], str] = {}
        # (kind, entity_id) -> loop time of the last emitted coalesced event.
        self._coalesced_last: dict[tuple[str, Optional[str]], float] = {}
        self._coalesced_pending: set[tuple[str, Optional[str]]] = set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def actor_count(self, actor_id: str) -> int:
        return sum(1 for owner in self._subscribers.values() if owner == actor_id)

    def acquire(self, actor_id: str) -> asyncio.Queue[TransferStateEvent]:
        if len(self._subscribers) >= self._max_global:
            raise StreamLimitExceededError("Too many active dashboard streams")
        if self.actor_count(actor_id) >= self._max_per_actor:
            raise StreamLimitExceededError("Too many concurrent streams for this account")
        queue: asyncio.Queue[TransferStateEvent] = asyncio.Queue(maxsize=16)
        self._subscribers[queue] = actor_id
        return queue

    def release(self, queue: asyncio.Queue[TransferStateEvent]) -> None:
        self._subscribers.pop(queue, None)

    def notify(self, kind: str, entity_id: Optional[str] = None) -> TransferStateEvent:
        self._seq += 1
        event = TransferStateEvent(
            seq=self._seq,
            kind=kind,
            entity_id=entity_id,
            at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        )
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
        return event

    def notify_coalesced(
        self,
        kind: str,
        entity_id: Optional[str] = None,
        *,
        interval_seconds: float = CHUNK_PROGRESS_INTERVAL_SECONDS,
    ) -> None:
        """Emit at most one event per interval for this entity.

        The first change emits at once; changes inside the interval schedule a
        single trailing event at the end of it.  Must run on the event loop.
        """
        if not self._subscribers:
            return
        key = (kind, entity_id)
        if key in self._coalesced_pending:
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        wait = self._coalesced_last.get(key, -math.inf) + interval_seconds - now
        if wait <= 0:
            self._emit_coalesced(key, now)
            return
        self._coalesced_pending.add(key)
        loop.call_later(wait, self._flush_coalesced, key)

    def _flush_coalesced(self, key: tuple[str, Optional[str]]) -> None:
        self._coalesced_pending.discard(key)
        self._emit_coalesced(key, asyncio.get_running_loop().time())

    def _emit_coalesced(self, key: tuple[str, Optional[str]], now: float) -> None:
        if len(self._coalesced_last) >= MAX_COALESCED_ENTITIES and key not in self._coalesced_last:
            # Entries older than any interval carry no throttling state.
            self._coalesced_last = {
                item: at
                for item, at in self._coalesced_last.items()
                if now - at < CHUNK_PROGRESS_INTERVAL_SECONDS * 60
            }
        self._coalesced_last[key] = now
        self.notify(*key)

    async def stream(
        self,
        actor_id: str,
        *,
        is_disconnected,
        queue: Optional[asyncio.Queue[TransferStateEvent]] = None,
        max_lifetime_seconds: float = MAX_STREAM_LIFETIME_SECONDS,
        keepalive_seconds: float = KEEPALIVE_SECONDS,
    ) -> AsyncIterator[str]:
        if queue is None:
            queue = self.acquire(actor_id)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(5.0, min(max_lifetime_seconds, MAX_STREAM_LIFETIME_SECONDS))
        try:
            connected = json.dumps(
                {
                    "seq": self._seq,
                    "mode": "state_change_only",
                    "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                },
                separators=(",", ":"),
            )
            yield f"event: connected\ndata: {connected}\n\n"

            while True:
                if await is_disconnected():
                    break
                remaining = deadline - loop.time()
                if remaining <= 0:
                    yield 'event: reconnect\ndata: {"reason":"session_refresh"}\n\n'
                    break
                timeout = min(keepalive_seconds, remaining)
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=timeout)
                    # Coalesce bursts within the queue so the UI gets the freshest state
                    while not queue.empty():
                        try:
                            event = queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    yield event.to_sse()
                except asyncio.TimeoutError:
                    if await is_disconnected():
                        break
                    yield ": keepalive\n\n"
        finally:
            self.release(queue)


transfer_event_bus = TransferEventBus()
