"""Authenticated node principals and node ownership checks."""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Annotated, Optional, Protocol

from fastapi import Cookie, Depends, Header, HTTPException, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import (
    ADMIN_BROWSER_COOKIE_NAME,
    AUTHORIZATION_ERROR,
    _admin_keys,
    _node_keys,
    admin_session_payload,
    allow_unconfigured_auth,
    api_key_header,
    authentication_error,
    node_id_for_api_key,
    resolve_admin_principal,
    verify_api_key,
)
from app.core.config import settings
from app.core.db import get_db
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialError, NodeCredentialManager
from app.repositories.node_repo import NodeRepository


class NodeTokenRepository(Protocol):
    async def get_by_access_token_hash(self, access_token_hash: str): ...
    async def get_by_access_token_hash_for_update(self, access_token_hash: str): ...
    async def get_by_node_id(self, node_id: str): ...


@dataclass(frozen=True)
class NodePrincipal:
    node_id: Optional[str]
    is_admin: bool = False
    auth_method: str = "node_token"
    node_status: str | None = None

    def can_access(self, node_id: str) -> bool:
        if self.is_admin:
            return True
        if not self.node_id:
            return False
        return secrets.compare_digest(self.node_id, node_id)


node_token_header = APIKeyHeader(
    name=settings.api.node_token_header,
    scheme_name="NodeAccessToken",
    auto_error=False,
)


def _node_credential_is_enabled(node) -> bool:
    status = getattr(node, "status", NodeStatus.ENABLED)
    value = status.value if hasattr(status, "value") else str(status)
    return value not in {NodeStatus.DRAFT.value, NodeStatus.DISABLED.value}


async def resolve_node_principal(
    *,
    node_token: Optional[str],
    api_key: Optional[str],
    node_repo: NodeTokenRepository,
    authorization: Optional[str] = None,
    session_cookie: Optional[str] = None,
    credential_manager: NodeCredentialManager | None = None,
    admin_session: AsyncSession | None = None,
) -> NodePrincipal:
    """Resolve a request credential into an admin or node-bound principal."""
    if api_key and verify_api_key(api_key, _admin_keys()):
        return NodePrincipal(node_id=None, is_admin=True, auth_method="admin_api_key")

    bearer = authorization or (f"Bearer {session_cookie}" if session_cookie else None)
    if admin_session_payload(bearer):
        await resolve_admin_principal(
            api_key=None,
            authorization=bearer,
            session=admin_session,
        )
        return NodePrincipal(node_id=None, is_admin=True, auth_method="admin_session")

    if node_token:
        try:
            manager = credential_manager or NodeCredentialManager()
            node = await node_repo.get_by_access_token_hash(manager.token_hash(node_token))
        except NodeCredentialError:
            node = None
        if (
            node
            and manager.verify(node, node_token)
            and _node_credential_is_enabled(node)
        ):
            raw_status = getattr(node, "status", NodeStatus.ENABLED)
            status = raw_status.value if hasattr(raw_status, "value") else str(raw_status)
            return NodePrincipal(
                node_id=node.node_id,
                auth_method="node_token",
                node_status=status,
            )

    if api_key:
        scoped_node_id = node_id_for_api_key(api_key)
        if scoped_node_id:
            node = await node_repo.get_by_node_id(scoped_node_id)
            if node and _node_credential_is_enabled(node):
                raw_status = getattr(node, "status", NodeStatus.ENABLED)
                status = raw_status.value if hasattr(raw_status, "value") else str(raw_status)
                return NodePrincipal(
                    node_id=scoped_node_id,
                    auth_method="scoped_node_api_key",
                    node_status=status,
                )
            raise authentication_error()
        if verify_api_key(api_key, _node_keys()):
            return NodePrincipal(node_id=None, auth_method="legacy_node_api_key")

    if (
        not node_token
        and not api_key
        and not _admin_keys()
        and not _node_keys()
        and allow_unconfigured_auth()
    ):
        return NodePrincipal(node_id=None, is_admin=True, auth_method="development")

    raise authentication_error()


async def get_node_principal(
    node_token: Optional[str] = Security(node_token_header),
    api_key: Optional[str] = Security(api_key_header),
    authorization: Annotated[Optional[str], Header(alias="Authorization")] = None,
    session_cookie: Annotated[Optional[str], Cookie(alias=ADMIN_BROWSER_COOKIE_NAME)] = None,
    db: AsyncSession = Depends(get_db),
) -> NodePrincipal:
    return await resolve_node_principal(
        node_token=node_token,
        api_key=api_key,
        node_repo=NodeRepository(db),
        authorization=authorization,
        session_cookie=session_cookie,
        admin_session=db,
    )


async def get_direct_node_principal(
    node_token: Optional[str] = Security(node_token_header),
    db: AsyncSession = Depends(get_db),
) -> NodePrincipal:
    """Authenticate a current per-node token."""
    if not node_token:
        raise authentication_error()
    manager = NodeCredentialManager()
    try:
        token_hash = manager.token_hash(node_token)
        node = await NodeRepository(db).get_by_access_token_hash_for_update(token_hash)
    except NodeCredentialError:
        node = None
    if (
        node is None
        or not manager.verify(node, node_token)
        or not _node_credential_is_enabled(node)
    ):
        raise authentication_error()
    raw_status = getattr(node, "status", NodeStatus.ENABLED)
    node_status = raw_status.value if hasattr(raw_status, "value") else str(raw_status)
    return NodePrincipal(
        node_id=node.node_id,
        auth_method="node_token",
        node_status=node_status,
    )


get_serial_managed_node_principal = get_direct_node_principal


def require_node_access(principal: NodePrincipal, node_id: str) -> None:
    if not principal.can_access(node_id):
        raise HTTPException(status_code=403, detail=AUTHORIZATION_ERROR)


def require_same_node(left_node_id: str, right_node_id: str) -> None:
    if not secrets.compare_digest(left_node_id, right_node_id):
        raise HTTPException(status_code=403, detail=AUTHORIZATION_ERROR)
