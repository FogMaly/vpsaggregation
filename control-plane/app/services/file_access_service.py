"""Simplified manifest access check (enterprise SCIM/posture shell stripped)."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol


class TransferAuthorizationError(Exception):
    """Stable public denial for a consumer attempting to access file data."""

    def __init__(self, reason: str = "policy denied") -> None:
        self.reason = reason
        super().__init__("Transfer data access denied")


class ManifestAccessAuthorizer(Protocol):
    async def require_access(
        self,
        manifest: object,
        node_id: str,
        *,
        for_update: bool = False,
    ) -> None: ...

    async def require_domain_membership(
        self,
        manifest: object,
        node_id: str,
        *,
        for_update: bool = False,
    ) -> None: ...


class AuthoritativeManifestAccessService:
    """Lightweight manifest authorizer for single-owner control-plane deployments.

    Authenticated, registered nodes in the control plane are allowed to
    participate in file transfers without SCIM/device-posture gates.
    """

    def __init__(self, *_args, **_kwargs) -> None:
        pass

    async def require_access(
        self,
        manifest: object,
        node_id: str,
        *,
        now: datetime | None = None,
        for_update: bool = False,
    ) -> None:
        if not node_id or not str(node_id).strip():
            raise TransferAuthorizationError("missing node_id")

    async def require_domain_membership(
        self,
        manifest: object,
        node_id: str,
        *,
        now: datetime | None = None,
        for_update: bool = False,
    ) -> None:
        if not node_id or not str(node_id).strip():
            raise TransferAuthorizationError("missing node_id")
