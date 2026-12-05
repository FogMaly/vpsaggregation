"""Mutual control service: platform -> client command queue, policy & audit (D8)."""
from __future__ import annotations

import asyncio
import json
import posixpath
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import EventSeverity, EventType
from app.models.client_command import (
    CLIENT_ACTION_KINDS,
    CLIENT_COMMAND_KINDS,
    ClientCommandORM,
    ClientCommandResultSubmit,
)
from app.models.event import EventORM
from app.models.node import NodeORM
from app.services.relay_v2_service import relay_v2_probe_cache

COMMAND_QUEUED_TTL_SECONDS = 900   # 15 min queued without claim -> expired
COMMAND_CLAIMED_TTL_SECONDS = 300  # 5 min claimed without result -> expired
CLIENT_COMMAND_POLL_STALE_SECONDS = 90


class ClientControlError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _parse_policy_tokens(raw_value: Any, valid_set: frozenset[str]) -> set[str]:
    if raw_value is None:
        return set(valid_set)
    if isinstance(raw_value, list):
        items = [str(v).strip().lower() for v in raw_value if str(v).strip()]
    else:
        text = str(raw_value).strip().lower()
        if text in {"", "none", "null"}:
            return set()
        if text in {"*", "all"}:
            return set(valid_set)
        items = [tok.strip() for tok in text.replace(";", "|").split("|") if tok.strip()]
    if "*" in items or "all" in items:
        return set(valid_set)
    if items == ["none"]:
        return set()
    return {tok for tok in items if tok in valid_set}


def parse_client_policy(tags: Optional[str]) -> tuple[set[str], set[str]]:
    """Parse (allowed_commands, allowed_client_actions) from `nodes.tags`.

    Default when omitted: allow all v1 commands and all v1 client actions (D8:
    policy-scoped, never hard-locked by default). Supports both JSON-object
    `nodes.tags` and CSV `key=a|b` tokens.
    """
    raw = str(tags or "").strip()
    allowed_commands = set(CLIENT_COMMAND_KINDS)
    allowed_actions = set(CLIENT_ACTION_KINDS)
    if not raw:
        return allowed_commands, allowed_actions

    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            if "allowed_commands" in obj:
                allowed_commands = _parse_policy_tokens(obj.get("allowed_commands"), CLIENT_COMMAND_KINDS)
            if "allowed_client_actions" in obj:
                allowed_actions = _parse_policy_tokens(obj.get("allowed_client_actions"), CLIENT_ACTION_KINDS)
            return allowed_commands, allowed_actions

    for token in raw.split(","):
        part = token.strip()
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        k = key.strip().lower()
        if k == "allowed_commands":
            allowed_commands = _parse_policy_tokens(val, CLIENT_COMMAND_KINDS)
        elif k == "allowed_client_actions":
            allowed_actions = _parse_policy_tokens(val, CLIENT_ACTION_KINDS)
    return allowed_commands, allowed_actions


def _normalize_pull_prefix(raw: str) -> Optional[str]:
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return None
    if text in {"*", "all"}:
        return "*"
    if text in {"none", "null"}:
        return None
    if not text.startswith("/"):
        return None
    parts = [p for p in text.split("/") if p]
    if any(p == ".." for p in parts):
        return None
    norm = posixpath.normpath(text)
    if not norm.startswith("/"):
        return None
    return norm


def parse_client_pull_policy(tags: Optional[str]) -> tuple[list[str], Optional[set[str]]]:
    """Parse `(allowed_pull_prefixes, allowed_pull_requesters)` from source client's `nodes.tags`.

    Default when omitted: `allowed_pull_prefixes = []` (deny cross-client pulls initiated by
    another client until explicitly allowlisted on the source client; admin-initiated transfers
    and source-initiated pushes remain unaffected).
    """
    raw = str(tags or "").strip()
    prefixes: list[str] = []
    requesters: Optional[set[str]] = None
    if not raw:
        return prefixes, requesters

    def _parse_prefixes(val: Any) -> list[str]:
        if val is None:
            return []
        if isinstance(val, list):
            items = [str(v).strip() for v in val if str(v).strip()]
        else:
            s = str(val).strip()
            if s.lower() in {"", "none", "null"}:
                return []
            if s.lower() in {"*", "all"}:
                return ["*"]
            items = [tok.strip() for tok in s.replace(";", "|").split("|") if tok.strip()]
        if any(i.lower() in {"*", "all"} for i in items):
            return ["*"]
        out: list[str] = []
        for item in items:
            norm = _normalize_pull_prefix(item)
            if norm and norm not in out:
                out.append(norm)
        return out

    def _parse_requesters(val: Any) -> Optional[set[str]]:
        if val is None:
            return None
        if isinstance(val, list):
            items = [str(v).strip() for v in val if str(v).strip()]
        else:
            s = str(val).strip()
            if s.lower() in {"*", "all"}:
                return None
            if s.lower() in {"", "none", "null"}:
                return set()
            items = [tok.strip() for tok in s.replace(";", "|").split("|") if tok.strip()]
        if any(i.lower() in {"*", "all"} for i in items):
            return None
        if [i.lower() for i in items] == ["none"]:
            return set()
        return set(items)

    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            if "allowed_pull_prefixes" in obj:
                prefixes = _parse_prefixes(obj.get("allowed_pull_prefixes"))
            if "allowed_pull_requesters" in obj:
                requesters = _parse_requesters(obj.get("allowed_pull_requesters"))
            return prefixes, requesters

    for token in raw.split(","):
        part = token.strip()
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        k = key.strip().lower()
        if k == "allowed_pull_prefixes":
            prefixes = _parse_prefixes(val)
        elif k == "allowed_pull_requesters":
            requesters = _parse_requesters(val)
    return prefixes, requesters


def check_client_pull_allowed(
    source_tags: Optional[str],
    *,
    requester_node_id: str,
    source_path: str,
) -> Optional[str]:
    """Validate whether `requester_node_id` may pull `source_path` from a source client.

    Returns `None` when permitted, or a short error code string when denied.
    """
    prefixes, requesters = parse_client_pull_policy(source_tags)
    if requesters is not None and requester_node_id not in requesters:
        return "pull_requester_denied"
    if not prefixes:
        return "pull_not_allowed_by_source_policy"
    if "*" in prefixes:
        return None
    norm_path = posixpath.normpath(str(source_path or "").strip().replace("\\", "/"))
    if not norm_path.startswith("/"):
        return "pull_path_not_in_allowlist"
    for prefix in prefixes:
        if prefix == "/":
            return None
        base = prefix.rstrip("/")
        if norm_path == base or norm_path.startswith(base + "/"):
            return None
    return "pull_path_not_in_allowlist"


class ClientCommandHub:
    """In-process wakeup & poller-presence tracker for long-polling clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_poll: dict[str, datetime] = {}
        self._waiters: dict[str, set[asyncio.Event]] = {}

    def note_poll(self, node_id: str, now: Optional[datetime] = None) -> None:
        with self._lock:
            self._last_poll[node_id] = now or datetime.utcnow()

    def last_poll(self, node_id: str) -> Optional[datetime]:
        with self._lock:
            return self._last_poll.get(node_id)

    def poller_online(
        self,
        node_id: str,
        *,
        within_seconds: int = CLIENT_COMMAND_POLL_STALE_SECONDS,
        now: Optional[datetime] = None,
    ) -> bool:
        seen = self.last_poll(node_id)
        if seen is None:
            return False
        return (now or datetime.utcnow()) - seen <= timedelta(seconds=within_seconds)

    def notify(self, node_id: str) -> None:
        with self._lock:
            waiters = list(self._waiters.get(node_id, ()))
        for ev in waiters:
            try:
                ev.set()
            except Exception:
                pass

    def register_waiter(self, node_id: str) -> asyncio.Event:
        ev = asyncio.Event()
        with self._lock:
            self._waiters.setdefault(node_id, set()).add(ev)
        return ev

    def unregister_waiter(self, node_id: str, ev: asyncio.Event) -> None:
        with self._lock:
            bucket = self._waiters.get(node_id)
            if bucket is not None:
                bucket.discard(ev)
                if not bucket:
                    self._waiters.pop(node_id, None)

    def clear(self) -> None:
        with self._lock:
            self._last_poll.clear()
            for bucket in self._waiters.values():
                for ev in bucket:
                    ev.set()
            self._waiters.clear()


client_command_hub = ClientCommandHub()


async def record_control_event(
    session: AsyncSession,
    *,
    event_type: EventType,
    source: str,
    target: Optional[str],
    payload: dict[str, Any],
    severity: EventSeverity = EventSeverity.INFO,
) -> EventORM:
    row = EventORM(
        event_id=f"evt_{uuid.uuid4().hex}",
        event_type=event_type.value,
        source=source[:64],
        target=target[:64] if target else None,
        payload_json=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        severity=severity.value,
        created_at=datetime.utcnow(),
    )
    session.add(row)
    return row


async def expire_stale_commands(session: AsyncSession, *, node_id: Optional[str] = None) -> int:
    now = datetime.utcnow()
    queued_cutoff = now - timedelta(seconds=COMMAND_QUEUED_TTL_SECONDS)
    claimed_cutoff = now - timedelta(seconds=COMMAND_CLAIMED_TTL_SECONDS)
    q1 = (
        update(ClientCommandORM)
        .where(
            ClientCommandORM.status == "queued",
            ClientCommandORM.created_at < queued_cutoff,
        )
        .values(status="expired", finished_at=now)
    )
    q2 = (
        update(ClientCommandORM)
        .where(
            ClientCommandORM.status == "claimed",
            ClientCommandORM.claimed_at.is_not(None),
            ClientCommandORM.claimed_at < claimed_cutoff,
        )
        .values(status="expired", finished_at=now)
    )
    if node_id:
        q1 = q1.where(ClientCommandORM.node_id == node_id)
        q2 = q2.where(ClientCommandORM.node_id == node_id)
    r1 = await session.execute(q1)
    r2 = await session.execute(q2)
    return int(r1.rowcount or 0) + int(r2.rowcount or 0)


async def enqueue_client_command(
    session: AsyncSession,
    *,
    node: NodeORM,
    kind: str,
    args: dict[str, Any],
    actor: str,
) -> ClientCommandORM:
    allowed_commands, _ = parse_client_policy(node.tags)
    if kind not in allowed_commands:
        raise ClientControlError(
            "command_not_allowed",
            f"Command '{kind}' is disallowed by policy on node {node.node_id}",
            status_code=403,
        )
    now = datetime.utcnow()
    cmd = ClientCommandORM(
        id=f"cmd_{secrets.token_hex(10)}",
        node_id=node.node_id,
        kind=kind,
        args_json=json.dumps(args or {}, ensure_ascii=False, separators=(",", ":")),
        status="queued",
        created_by=actor[:128],
        created_at=now,
    )
    session.add(cmd)
    await record_control_event(
        session,
        event_type=EventType.CLIENT_COMMAND_CREATED,
        source=actor,
        target=node.node_id,
        payload={"command_id": cmd.id, "kind": kind, "args": args or {}},
    )
    await session.commit()
    await session.refresh(cmd)
    client_command_hub.notify(node.node_id)
    return cmd


async def list_client_commands(
    session: AsyncSession,
    *,
    node_id: str,
    limit: int = 50,
) -> list[ClientCommandORM]:
    expired = await expire_stale_commands(session, node_id=node_id)
    if expired:
        await session.commit()
    stmt = (
        select(ClientCommandORM)
        .where(ClientCommandORM.node_id == node_id)
        .order_by(ClientCommandORM.created_at.desc(), ClientCommandORM.id.desc())
        .limit(max(1, min(int(limit), 200)))
    )
    return list((await session.execute(stmt)).scalars().all())


async def _try_claim_one(session: AsyncSession, node_id: str) -> Optional[ClientCommandORM]:
    await expire_stale_commands(session, node_id=node_id)
    stmt = (
        select(ClientCommandORM)
        .where(
            ClientCommandORM.node_id == node_id,
            ClientCommandORM.status == "queued",
        )
        .order_by(ClientCommandORM.created_at.asc(), ClientCommandORM.id.asc())
        .limit(1)
    )
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    cmd = (await session.execute(stmt)).scalar_one_or_none()
    if cmd is None:
        await session.commit()
        return None
    cmd.status = "claimed"
    cmd.claimed_at = datetime.utcnow()
    await session.commit()
    await session.refresh(cmd)
    return cmd


async def claim_next_client_command(
    session: AsyncSession,
    *,
    node_id: str,
    wait_seconds: float = 25.0,
) -> Optional[ClientCommandORM]:
    """Claim one queued command for `node_id`, long-polling up to `wait_seconds`."""
    client_command_hub.note_poll(node_id)
    cmd = await _try_claim_one(session, node_id)
    if cmd is not None or wait_seconds <= 0:
        return cmd

    deadline = time.monotonic() + min(25.0, max(0.0, float(wait_seconds)))
    waiter = client_command_hub.register_waiter(node_id)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            waiter.clear()
            try:
                # Single-process wakes immediately via `waiter.set()` in `enqueue_client_command`;
                # 10s fallback poll covers multi-worker setups without hammering DB every second.
                await asyncio.wait_for(waiter.wait(), timeout=min(remaining, 10.0))
            except asyncio.TimeoutError:
                pass
            client_command_hub.note_poll(node_id)
            await session.rollback()
            cmd = await _try_claim_one(session, node_id)
            if cmd is not None:
                return cmd
    finally:
        client_command_hub.unregister_waiter(node_id, waiter)


async def submit_client_command_result(
    session: AsyncSession,
    *,
    node_id: str,
    command_id: str,
    payload: ClientCommandResultSubmit,
) -> ClientCommandORM:
    cmd = (
        await session.execute(
            select(ClientCommandORM).where(ClientCommandORM.id == command_id)
        )
    ).scalar_one_or_none()
    if cmd is None:
        raise ClientControlError("command_not_found", "Client command not found", status_code=404)
    if cmd.node_id != node_id:
        raise ClientControlError(
            "command_forbidden",
            "Client may only report results for its own commands",
            status_code=403,
        )
    if cmd.status in {"done", "failed", "expired"}:
        return cmd
    result_body: dict[str, Any] = dict(payload.result or {})
    if payload.error:
        result_body["error"] = payload.error
    cmd.status = payload.status or "done"
    cmd.finished_at = datetime.utcnow()
    cmd.result_json = json.dumps(result_body, ensure_ascii=False, separators=(",", ":"))
    await record_control_event(
        session,
        event_type=EventType.CLIENT_COMMAND_FINISHED,
        source=f"node:{node_id}",
        target=node_id,
        payload={
            "command_id": cmd.id,
            "kind": cmd.kind,
            "status": cmd.status,
            "error": payload.error,
        },
        severity=EventSeverity.WARNING if cmd.status == "failed" else EventSeverity.INFO,
    )
    await session.commit()
    await session.refresh(cmd)
    return cmd


async def set_relay_drain_state(
    session: AsyncSession,
    *,
    relay_node: NodeORM,
    drained: bool,
    actor: str,
    reason: Optional[str] = None,
) -> NodeORM:
    now = datetime.utcnow()
    relay_node.relay_drained = bool(drained)
    relay_node.relay_drained_at = now if drained else None
    relay_node.relay_drain_reason = (reason or "").strip()[:256] or None if drained else None
    relay_node.relay_drained_by = actor[:128] if drained else None
    relay_node.updated_at = now
    await record_control_event(
        session,
        event_type=EventType.RELAY_DRAINED if drained else EventType.RELAY_UNDRAINED,
        source=actor,
        target=relay_node.node_id,
        payload={
            "relay_id": relay_node.node_id,
            "action": "drain" if drained else "undrain",
            "reason": relay_node.relay_drain_reason,
        },
    )
    await session.commit()
    await session.refresh(relay_node)
    if not drained:
        relay_v2_probe_cache.clear()
    return relay_node


async def set_relay_node_policy(
    session: AsyncSession,
    *,
    relay_node: NodeORM,
    actor: str,
    parallelism_cap: Optional[int],
    rate_limit_mbps: Optional[float],
    update_parallelism: bool = False,
    update_rate_limit: bool = False,
) -> NodeORM:
    if update_parallelism:
        relay_node.relay_parallelism_cap = parallelism_cap
    if update_rate_limit:
        relay_node.relay_rate_limit_mbps = rate_limit_mbps
    relay_node.updated_at = datetime.utcnow()
    await record_control_event(
        session,
        event_type=EventType.RELAY_POLICY_UPDATED,
        source=actor,
        target=relay_node.node_id,
        payload={
            "relay_id": relay_node.node_id,
            "relay_parallelism_cap": relay_node.relay_parallelism_cap,
            "relay_rate_limit_mbps": relay_node.relay_rate_limit_mbps,
        },
    )
    await session.commit()
    await session.refresh(relay_node)
    return relay_node
