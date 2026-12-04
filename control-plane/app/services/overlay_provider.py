"""Provider-neutral contracts for private overlay control planes.

The capability model is deliberately semantic.  A NetBird route resource is
not advertised as a Tailscale/Headscale route approval, and deleting a peer is
not advertised as expiring its node key.  Callers must select a capability
before invoking a mutation so unsupported translations fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from app.services.overlay_service import (
    CreatedNodeEnrollment,
    CreatedPreAuthKey,
    OverlayHealth,
    OverlayNode,
    OverlayService,
    OverlayServiceError,
)


class OverlayCapability(str, Enum):
    NODE_LIST = "node.list"
    NODE_EXPIRE = "node.expire"
    NODE_REVOKE = "node.revoke"
    NODE_TAGS = "node.tags"
    ENROLLMENT_CREATE = "enrollment.create"
    ENROLLMENT_REVOKE = "enrollment.revoke"
    ROUTE_APPROVAL = "route.approval"
    ROUTE_RESOURCE_TOGGLE = "route.resource_toggle"
    ROUTE_READBACK = "route.readback"
    POLICY_VALIDATE = "policy.validate"
    POLICY_READBACK = "policy.readback"
    POLICY_PUBLISH = "policy.publish"
    GRANTS_PUBLISH = "grants.publish"
    RELAYS = "relays"
    FLOW_LOGS = "flow_logs"


class RouteControlModel(str, Enum):
    APPROVAL_SET = "approval_set"
    RESOURCE_TOGGLE = "resource_toggle"
    UNSUPPORTED = "unsupported"


class PolicyControlModel(str, Enum):
    POLICY_FILE = "policy_file"
    RESOURCE_COLLECTION_READ_ONLY = "resource_collection_read_only"
    UNSUPPORTED = "unsupported"


class NodeRevocationModel(str, Enum):
    KEY_EXPIRY = "key_expiry"
    PEER_DELETE = "peer_delete"
    UNSUPPORTED = "unsupported"


class OverlayCapabilityError(OverlayServiceError):
    """Raised before I/O when a provider cannot honor the requested contract."""

    def __init__(self, provider: str, capability: OverlayCapability) -> None:
        self.provider = provider
        self.capability = capability
        super().__init__(f"{provider} does not support {capability.value}")


@dataclass(frozen=True)
class OverlayProviderCapabilities:
    supported: frozenset[OverlayCapability]
    route_model: RouteControlModel
    policy_model: PolicyControlModel
    node_revocation_model: NodeRevocationModel

    def supports(self, capability: OverlayCapability) -> bool:
        return capability in self.supported

    def require(self, provider: str, capability: OverlayCapability) -> None:
        if not self.supports(capability):
            raise OverlayCapabilityError(provider, capability)

    def as_matrix(self) -> Mapping[str, bool]:
        return MappingProxyType(
            {capability.value: self.supports(capability) for capability in OverlayCapability}
        )

    # Compatibility properties for the original Phase-1 provider abstraction.
    @property
    def enrollment(self) -> bool:
        return self.supports(OverlayCapability.ENROLLMENT_CREATE)

    @property
    def node_expiry(self) -> bool:
        return self.supports(OverlayCapability.NODE_EXPIRE)

    @property
    def node_tags(self) -> bool:
        return self.supports(OverlayCapability.NODE_TAGS)

    @property
    def subnet_routes(self) -> bool:
        return self.supports(OverlayCapability.ROUTE_APPROVAL)

    @property
    def policy_publish(self) -> bool:
        return self.supports(OverlayCapability.POLICY_PUBLISH)

    @property
    def relays(self) -> bool:
        return self.supports(OverlayCapability.RELAYS)

    @property
    def flow_logs(self) -> bool:
        return self.supports(OverlayCapability.FLOW_LOGS)


@dataclass(frozen=True)
class OverlayRouteState:
    """Normalized route observation without hiding provider route semantics."""

    available_routes: tuple[str, ...]
    enabled_routes: tuple[str, ...]


def _capabilities(
    *supported: OverlayCapability,
    route_model: RouteControlModel,
    policy_model: PolicyControlModel,
    node_revocation_model: NodeRevocationModel,
) -> OverlayProviderCapabilities:
    return OverlayProviderCapabilities(
        supported=frozenset(supported),
        route_model=route_model,
        policy_model=policy_model,
        node_revocation_model=node_revocation_model,
    )


HEADSCALE_CAPABILITIES = _capabilities(
    OverlayCapability.NODE_LIST,
    OverlayCapability.NODE_EXPIRE,
    OverlayCapability.NODE_REVOKE,
    OverlayCapability.NODE_TAGS,
    OverlayCapability.ENROLLMENT_CREATE,
    OverlayCapability.ENROLLMENT_REVOKE,
    OverlayCapability.ROUTE_APPROVAL,
    OverlayCapability.ROUTE_READBACK,
    OverlayCapability.POLICY_VALIDATE,
    route_model=RouteControlModel.APPROVAL_SET,
    policy_model=PolicyControlModel.POLICY_FILE,
    node_revocation_model=NodeRevocationModel.KEY_EXPIRY,
)

TAILSCALE_ENTERPRISE_CAPABILITIES = _capabilities(
    OverlayCapability.NODE_LIST,
    OverlayCapability.NODE_EXPIRE,
    OverlayCapability.NODE_REVOKE,
    OverlayCapability.NODE_TAGS,
    OverlayCapability.ENROLLMENT_CREATE,
    OverlayCapability.ENROLLMENT_REVOKE,
    OverlayCapability.ROUTE_APPROVAL,
    OverlayCapability.ROUTE_READBACK,
    OverlayCapability.POLICY_VALIDATE,
    OverlayCapability.POLICY_READBACK,
    OverlayCapability.POLICY_PUBLISH,
    OverlayCapability.GRANTS_PUBLISH,
    route_model=RouteControlModel.APPROVAL_SET,
    policy_model=PolicyControlModel.POLICY_FILE,
    node_revocation_model=NodeRevocationModel.KEY_EXPIRY,
)

NETBIRD_CAPABILITIES = _capabilities(
    OverlayCapability.NODE_LIST,
    OverlayCapability.NODE_REVOKE,
    OverlayCapability.ENROLLMENT_CREATE,
    OverlayCapability.ENROLLMENT_REVOKE,
    OverlayCapability.ROUTE_RESOURCE_TOGGLE,
    OverlayCapability.ROUTE_READBACK,
    OverlayCapability.POLICY_READBACK,
    route_model=RouteControlModel.RESOURCE_TOGGLE,
    policy_model=PolicyControlModel.RESOURCE_COLLECTION_READ_ONLY,
    node_revocation_model=NodeRevocationModel.PEER_DELETE,
)

PROVIDER_CAPABILITY_MATRIX: Mapping[str, OverlayProviderCapabilities] = MappingProxyType(
    {
        "headscale": HEADSCALE_CAPABILITIES,
        "tailscale_enterprise": TAILSCALE_ENTERPRISE_CAPABILITIES,
        "netbird": NETBIRD_CAPABILITIES,
    }
)


@runtime_checkable
class OverlayProvider(Protocol):
    name: str
    capabilities: OverlayProviderCapabilities

    async def health(self) -> OverlayHealth: ...
    async def list_nodes(self) -> list[OverlayNode]: ...
    async def create_node_enrollment(self) -> CreatedNodeEnrollment: ...
    async def create_preauth_key(
        self,
        *,
        user_id: int,
        expiration_seconds: int,
        reusable: bool = False,
        ephemeral: bool = False,
        acl_tags: Sequence[str] = (),
    ) -> CreatedPreAuthKey: ...
    async def expire_node(self, node_id: str) -> None: ...
    async def revoke_node(self, node_id: str) -> None: ...
    async def node_is_revoked(self, node_id: str) -> bool: ...
    async def set_node_tags(self, node_id: str, tags: Sequence[str]) -> None: ...
    async def read_route_state(self, node_id: str) -> OverlayRouteState: ...
    async def set_route_approval(
        self, node_id: str, prefix: str, *, enabled: bool
    ) -> list[str]: ...
    async def validate_policy(self, policy: Mapping[str, Any]) -> None: ...
    async def read_policy(self) -> Mapping[str, Any]: ...
    async def publish_policy(self, policy: Mapping[str, Any]) -> Mapping[str, Any]: ...
    async def revoke_enrollment(self, key_id: str) -> None: ...
    async def enrollment_is_revoked(self, key_id: str) -> bool: ...


class HeadscaleProvider:
    """Adapter that keeps Headscale-specific API shapes out of business services."""

    name = "headscale"

    def __init__(self, service: OverlayService | None = None) -> None:
        self.service = service or OverlayService()
        supported = set(HEADSCALE_CAPABILITIES.supported)
        if self.service.config.policy_mode == "database":
            supported.update(
                {
                    OverlayCapability.POLICY_READBACK,
                    OverlayCapability.POLICY_PUBLISH,
                }
            )
        self.capabilities = OverlayProviderCapabilities(
            supported=frozenset(supported),
            route_model=HEADSCALE_CAPABILITIES.route_model,
            policy_model=HEADSCALE_CAPABILITIES.policy_model,
            node_revocation_model=HEADSCALE_CAPABILITIES.node_revocation_model,
        )

    async def health(self) -> OverlayHealth:
        return await self.service.health()

    async def list_nodes(self) -> list[OverlayNode]:
        return await self.service.list_nodes()

    async def create_node_enrollment(self) -> CreatedNodeEnrollment:
        return await self.service.create_node_enrollment()

    async def create_preauth_key(self, **kwargs: Any) -> CreatedPreAuthKey:
        return await self.service.create_preauth_key(**kwargs)

    async def expire_node(self, node_id: str) -> None:
        await self.service.expire_node_verified(node_id)

    async def revoke_node(self, node_id: str) -> None:
        await self.service.expire_node_verified(node_id)

    async def node_is_revoked(self, node_id: str) -> bool:
        return await self.service.node_is_expired_or_absent(node_id)

    async def set_node_tags(self, node_id: str, tags: Sequence[str]) -> None:
        await self.service.set_node_tags(node_id, tags)

    async def read_route_state(self, node_id: str) -> OverlayRouteState:
        observed = next((node for node in await self.list_nodes() if node.id == node_id), None)
        if observed is None:
            from app.services.overlay_service import OverlayNotFoundError

            raise OverlayNotFoundError
        return OverlayRouteState(
            available_routes=tuple(observed.available_routes),
            enabled_routes=tuple(observed.approved_routes),
        )

    async def set_route_approval(
        self, node_id: str, prefix: str, *, enabled: bool
    ) -> list[str]:
        return await self.service.set_route_approval(node_id, prefix, enabled=enabled)

    async def validate_policy(self, policy: Mapping[str, Any]) -> None:
        await self.service.check_policy(policy)

    async def read_policy(self) -> Mapping[str, Any]:
        self.capabilities.require(self.name, OverlayCapability.POLICY_READBACK)
        return await self.service.read_policy()

    async def publish_policy(self, policy: Mapping[str, Any]) -> Mapping[str, Any]:
        self.capabilities.require(self.name, OverlayCapability.POLICY_PUBLISH)
        return await self.service.publish_policy(policy)

    async def revoke_enrollment(self, key_id: str) -> None:
        await self.service.revoke_enrollment_verified(key_id)

    async def enrollment_is_revoked(self, key_id: str) -> bool:
        return await self.service.enrollment_is_revoked(key_id)
