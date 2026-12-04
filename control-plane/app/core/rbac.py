"""Simplified single-admin authorization dependencies (enterprise RBAC/MFA stripped)."""
from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends

from app.core.auth import AdminPrincipal, get_authenticated_admin_principal


PERMISSION_ADMIN_READ = "admin:read"
PERMISSION_ADMIN_WRITE = "admin:write"
PERMISSION_ACCOUNT_SELF = "account:self"
PERMISSION_APPROVAL_REQUEST = "approval:request"
PERMISSION_APPROVAL_DECIDE = "approval:decide"
PERMISSION_AUDIT_READ = "audit:read"
PERMISSION_NETWORK_READ = "network:read"
PERMISSION_NETWORK_WRITE = "network:write"
PERMISSION_STORAGE_READ = "storage:read"
PERMISSION_STORAGE_WRITE = "storage:write"
PERMISSION_RESOURCE_POOL_READ = "resource-pool:read"
PERMISSION_RESOURCE_POOL_WRITE = "resource-pool:write"
PERMISSION_TRANSFER_READ = "transfer:read"
PERMISSION_TRANSFER_WRITE = "transfer:write"
PERMISSION_REMOTE_EXEC = "remote-exec:write"
PERMISSION_LEGACY_ADMIN = "legacy:admin"

ALL_ADMIN_PERMISSIONS = frozenset(
    {
        PERMISSION_ADMIN_READ,
        PERMISSION_ADMIN_WRITE,
        PERMISSION_ACCOUNT_SELF,
        PERMISSION_APPROVAL_REQUEST,
        PERMISSION_APPROVAL_DECIDE,
        PERMISSION_AUDIT_READ,
        PERMISSION_NETWORK_READ,
        PERMISSION_NETWORK_WRITE,
        PERMISSION_STORAGE_READ,
        PERMISSION_STORAGE_WRITE,
        PERMISSION_RESOURCE_POOL_READ,
        PERMISSION_RESOURCE_POOL_WRITE,
        PERMISSION_TRANSFER_READ,
        PERMISSION_TRANSFER_WRITE,
        PERMISSION_REMOTE_EXEC,
        PERMISSION_LEGACY_ADMIN,
    }
)


def permissions_for_role(_role: str = "platform_admin") -> frozenset[str]:
    """Single-admin mode grants full control-plane permissions."""
    return ALL_ADMIN_PERMISSIONS


def require_permissions(
    *permissions: str,
    step_up: bool = False,
) -> Callable[..., AdminPrincipal]:
    """Require an authenticated administrator session or API key."""
    async def dependency(
        principal: AdminPrincipal = Depends(get_authenticated_admin_principal),
    ) -> AdminPrincipal:
        return principal

    dependency.required_permissions = frozenset(permissions)  # type: ignore[attr-defined]
    dependency.requires_step_up = False  # type: ignore[attr-defined]
    return dependency


def enforce_permissions(
    principal: AdminPrincipal,
    *permissions: str,
    step_up: bool = False,
) -> None:
    """No-op in single-admin mode once authenticated."""
    return None
