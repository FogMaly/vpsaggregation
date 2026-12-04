"""Shared FastAPI authentication dependencies for mixed admin/direct-node routes."""
from __future__ import annotations

from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, Security, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import (
    ADMIN_BROWSER_COOKIE_NAME,
    AdminPrincipal,
    admin_authorization_value,
    api_key_header,
    node_id_for_api_key,
    resolve_admin_principal,
)
from app.core.db import get_db
from app.core.principal import (
    NodePrincipal,
    get_direct_node_principal,
    node_token_header,
)
from app.core.rbac import (
    PERMISSION_TRANSFER_READ,
    PERMISSION_TRANSFER_WRITE,
    enforce_permissions,
)

TransferRoutePrincipal = AdminPrincipal | NodePrincipal


def require_admin_or_direct_node(permission: str):
    """Authorize one transfer/relay route as an exact admin or direct node actor.

    Browser/API administrators retain the existing RBAC matrix.  A node must
    present its versioned ``X-Node-Token`` directly; legacy scoped API keys
    cannot select the node branch.  Mixed node/admin credentials are rejected
    so credential precedence can never change the audited actor.
    """
    if permission not in {PERMISSION_TRANSFER_READ, PERMISSION_TRANSFER_WRITE}:
        raise ValueError("Mixed transfer dependency contains an unknown permission")

    async def dependency(
        node_token: str | None = Security(node_token_header),
        api_key: str | None = Security(api_key_header),
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
        browser_session: Annotated[
            str | None,
            Cookie(alias=ADMIN_BROWSER_COOKIE_NAME),
        ] = None,
        db: AsyncSession = Depends(get_db),
    ) -> TransferRoutePrincipal:
        if node_token:
            if api_key or authorization or browser_session:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Ambiguous transfer credentials",
                )
            principal = await get_direct_node_principal(
                node_token=node_token,
                db=db,
            )
            return require_direct_node_credential(principal)

        if api_key and node_id_for_api_key(api_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Direct node credential required",
            )
        principal = await resolve_admin_principal(
            api_key=api_key,
            authorization=admin_authorization_value(
                authorization,
                browser_session,
            ),
            session=db,
        )
        enforce_permissions(principal, permission)
        return principal

    dependency.required_permissions = frozenset({permission})  # type: ignore[attr-defined]
    dependency.allows_direct_node = True  # type: ignore[attr-defined]
    return dependency
