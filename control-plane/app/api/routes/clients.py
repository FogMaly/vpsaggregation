"""Mutual control API routes between VPS platform and registered clients (D8, D9)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.library_path import TargetFolderError, normalize_target_folder
from app.api.routes.data_plane import require_direct_node_credential
from app.api.routes.relay_v2 import (
    create_client_transfer_job,
    is_client_node,
    is_nas_node,
    is_relay_provider_node,
)
from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.enums import NodeStatus
from app.core.principal import NodePrincipal
from app.core.rbac import (
    PERMISSION_TRANSFER_READ,
    PERMISSION_TRANSFER_WRITE,
    require_permissions,
)
from app.models.client_command import (
    ClientCommandCreate,
    ClientCommandORM,
    ClientCommandResponse,
    ClientCommandResultSubmit,
)
from app.models.node import NodeORM
from app.repositories.node_repo import NodeRepository
from app.services.client_control_service import (
    ClientControlError,
    claim_next_client_command,
    client_command_hub,
    enqueue_client_command,
    list_client_commands,
    parse_client_policy,
    parse_client_pull_policy,
    set_relay_drain_state,
    submit_client_command_result,
)
from app.services.relay_v2_service import relay_v2_store

router = APIRouter(prefix="/clients", tags=["clients"])


class SelfClientTransferCreate(BaseModel):
    """Client-initiated D7 transfer (`source_node_id` defaults to calling client)."""

    model_config = ConfigDict(extra="forbid")

    source_node_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    target_node_id: str = Field(..., min_length=1, max_length=64)
    source_path: str = Field(..., min_length=1, max_length=1024)
    file_name: Optional[str] = Field(default=None, max_length=255)
    size_bytes: Optional[int] = Field(default=None, ge=1, le=500 * 1024**3)
    content_hash: Optional[str] = Field(default=None, min_length=64, max_length=128)
    target_folder: Optional[str] = Field(default=None, max_length=255)

    @field_validator("target_folder", mode="before")
    @classmethod
    def _validate_target_folder(cls, value: Any) -> Optional[str]:
        if value is None or value == "":
            return None
        try:
            return normalize_target_folder(value)
        except TargetFolderError as exc:
            raise ValueError(str(exc)) from None


class SelfRelayActionRequest(BaseModel):
    """Client-initiated relay drain/undrain request."""

    model_config = ConfigDict(extra="forbid")

    relay_id: str = Field(..., min_length=1, max_length=64)
    action: Literal["drain", "undrain"]
    reason: Optional[str] = Field(default=None, max_length=256)


async def _load_active_client_node(session: AsyncSession, node_id: str) -> NodeORM:
    node = await NodeRepository(session).get_by_node_id(node_id)
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Client node {node_id} not found")
    raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
    if raw_status in {NodeStatus.DRAFT.value, NodeStatus.DISABLED.value} or node.access_token_revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Client node is not active")
    if not is_client_node(node):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Node is not a registered client")
    return node


# -- Client-owned `/self/*` routes MUST be registered BEFORE `/{node_id}/*` ----


@router.get("/self/commands/next")
async def poll_next_client_command(
    response: Response,
    wait_seconds: int = Query(default=25, ge=0, le=25),
    principal: NodePrincipal = Depends(require_direct_node_credential),
    session: AsyncSession = Depends(get_db),
):
    """Long-poll up to 25s for one queued platform command; returns 204 when idle."""
    response.headers["Cache-Control"] = "no-store"
    node_id = str(principal.node_id)
    await _load_active_client_node(session, node_id)
    cmd = await claim_next_client_command(session, node_id=node_id, wait_seconds=float(wait_seconds))
    if cmd is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})
    return ClientCommandResponse.from_orm_row(cmd)


@router.post("/self/commands/{command_id}/result", response_model=ClientCommandResponse)
async def report_client_command_result(
    command_id: str,
    payload: ClientCommandResultSubmit,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    session: AsyncSession = Depends(get_db),
):
    """Report execution result for a previously claimed command."""
    node_id = str(principal.node_id)
    await _load_active_client_node(session, node_id)
    try:
        cmd = await submit_client_command_result(
            session,
            node_id=node_id,
            command_id=command_id,
            payload=payload,
        )
    except ClientControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from None
    return ClientCommandResponse.from_orm_row(cmd)


@router.post("/self/transfers", status_code=status.HTTP_201_CREATED)
async def create_self_client_transfer(
    payload: SelfClientTransferCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    session: AsyncSession = Depends(get_db),
):
    """Client initiates a D7 client-to-client transfer (subject to `allowed_client_actions`)."""
    caller_id = str(principal.node_id)
    node = await _load_active_client_node(session, caller_id)
    _, allowed_actions = parse_client_policy(node.tags)
    if "transfer" not in allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "client_action_denied", "message": "Action 'transfer' is disallowed by policy"},
        )
    src_id = (payload.source_node_id or caller_id).strip()
    dst_id = payload.target_node_id.strip()
    if caller_id not in {src_id, dst_id}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Client may only initiate transfers involving itself",
        )
    return await create_client_transfer_job(
        session,
        source_node_id=src_id,
        target_node_id=dst_id,
        source_path=payload.source_path,
        actor=f"node:{caller_id}",
        file_name=payload.file_name,
        size_bytes=payload.size_bytes,
        content_hash=payload.content_hash,
        target_folder=payload.target_folder,
    )


@router.get("/self/transfers/{transfer_job_id}")
async def get_self_client_transfer(
    transfer_job_id: str,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    session: AsyncSession = Depends(get_db),
):
    """Read status of one client-to-client transfer involving this client."""
    caller_id = str(principal.node_id)
    await _load_active_client_node(session, caller_id)
    job = relay_v2_store.get_fetch(transfer_job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transfer not found")
    if caller_id not in {job.source_node_id, job.requester_node_id}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this transfer")
    return relay_v2_store.fetch_status_payload(transfer_job_id)


@router.post("/self/relay-actions")
async def execute_self_relay_action(
    payload: SelfRelayActionRequest,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    session: AsyncSession = Depends(get_db),
):
    """Client drains or undrains one relay node (policy-gated & audited in `events`)."""
    caller_id = str(principal.node_id)
    client_node = await _load_active_client_node(session, caller_id)
    _, allowed_actions = parse_client_policy(client_node.tags)
    action_key = f"relay_{payload.action}"
    if action_key not in allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "client_action_denied", "message": f"Action '{action_key}' is disallowed by policy"},
        )
    relay_node = await NodeRepository(session).get_by_node_id(payload.relay_id.strip())
    if relay_node is None or not is_relay_provider_node(relay_node):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Relay {payload.relay_id} not found")
    if (
        payload.action == "undrain"
        and bool(getattr(relay_node, "relay_drained", False))
        and getattr(relay_node, "relay_drained_by", None)
        and not str(relay_node.relay_drained_by).startswith("node:")
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "admin_drain_protected",
                "message": "Relay was drained by an administrator and can only be undrained by an administrator",
            },
        )
    updated = await set_relay_drain_state(
        session,
        relay_node=relay_node,
        drained=(payload.action == "drain"),
        actor=f"node:{caller_id}",
        reason=payload.reason,
    )
    return {
        "relay_id": updated.node_id,
        "action": payload.action,
        "relay_drained": bool(updated.relay_drained),
        "relay_drained_at": updated.relay_drained_at.isoformat() + "Z" if updated.relay_drained_at else None,
        "relay_drain_reason": updated.relay_drain_reason,
        "relay_drained_by": updated.relay_drained_by,
    }


# -- Admin routes (VPS platform console) ---------------------------------------


@router.get("")
async def list_clients(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    session: AsyncSession = Depends(get_db),
):
    """List registered NAS/client nodes, their liveness, policies, and latest status."""
    now = datetime.utcnow()
    rows = list((await session.execute(select(NodeORM).limit(500))).scalars().all())
    clients = [n for n in rows if is_client_node(n)]
    clients.sort(key=lambda n: (0 if is_nas_node(n) else 1, str(n.node_id or "").lower()))

    items = []
    for node in clients:
        allowed_commands, allowed_actions = parse_client_policy(node.tags)
        pull_prefixes, pull_requesters = parse_client_pull_policy(node.tags)
        last_status_row = (
            await session.execute(
                select(ClientCommandORM)
                .where(
                    ClientCommandORM.node_id == node.node_id,
                    ClientCommandORM.kind == "status",
                    ClientCommandORM.status == "done",
                )
                .order_by(ClientCommandORM.finished_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        hb_online = bool(
            (node.status.value if hasattr(node.status, "value") else str(node.status)) == NodeStatus.ACTIVE.value
            and (
                node.last_heartbeat_at is not None
                and (now - node.last_heartbeat_at).total_seconds() <= 300
            )
        )
        consumer_last = relay_v2_store.consumer_last_seen(node.node_id)
        cmd_last = client_command_hub.last_poll(node.node_id)
        items.append(
            {
                "node_id": node.node_id,
                "name": node.name,
                "is_nas": is_nas_node(node),
                "region": node.region,
                "status": node.status.value if hasattr(node.status, "value") else str(node.status),
                "role": node.role,
                "roles": node.roles,
                "tags": node.tags,
                "heartbeat_online": hb_online,
                "consumer_online": relay_v2_store.consumer_online(node.node_id, now=now),
                "receive_paused": relay_v2_store.consumer_paused(node.node_id),
                "command_poller_online": client_command_hub.poller_online(node.node_id, now=now),
                "last_heartbeat_at": node.last_heartbeat_at.isoformat() + "Z" if node.last_heartbeat_at else None,
                "last_consumer_poll_at": consumer_last.isoformat() + "Z" if consumer_last else None,
                "last_command_poll_at": cmd_last.isoformat() + "Z" if cmd_last else None,
                "allowed_commands": sorted(allowed_commands),
                "allowed_client_actions": sorted(allowed_actions),
                "allowed_pull_prefixes": pull_prefixes,
                "allowed_pull_requesters": sorted(pull_requesters) if pull_requesters is not None else None,
                "last_status_command": (
                    ClientCommandResponse.from_orm_row(last_status_row).model_dump(mode="json")
                    if last_status_row is not None
                    else None
                ),
            }
        )
    return {"clients": items}


@router.post("/{node_id}/commands", response_model=ClientCommandResponse, status_code=status.HTTP_201_CREATED)
async def create_client_command(
    node_id: str,
    payload: ClientCommandCreate,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    session: AsyncSession = Depends(get_db),
):
    """Admin enqueues one platform -> client command (audited in `events`)."""
    node = await _load_active_client_node(session, node_id)
    try:
        cmd = await enqueue_client_command(
            session,
            node=node,
            kind=payload.kind,
            args=payload.args,
            actor=principal.actor_id,
        )
    except ClientControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from None
    return ClientCommandResponse.from_orm_row(cmd)


@router.get("/{node_id}/commands", response_model=list[ClientCommandResponse])
async def get_client_commands(
    node_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    session: AsyncSession = Depends(get_db),
):
    """Admin reads command queue & execution history for one client."""
    node = await NodeRepository(session).get_by_node_id(node_id)
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Client node {node_id} not found")
    rows = await list_client_commands(session, node_id=node_id, limit=limit)
    return [ClientCommandResponse.from_orm_row(row) for row in rows]
