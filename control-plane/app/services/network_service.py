"""Enterprise network identity, path, route, service, and policy workflows."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
import difflib
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Mapping, Sequence
from uuid import uuid4

from app.models.network import (
    IdentityState,
    NetworkEnrollmentORM,
    NetworkIdentityBind,
    NetworkIdentityORM,
    NetworkIdentityResponse,
    NetworkLinkORM,
    NetworkLinkReport,
    NetworkLinkResponse,
    NetworkPolicyAuditORM,
    NetworkPolicyCreate,
    NetworkPolicyDeploymentORM,
    NetworkPolicyDeploymentResponse,
    NetworkPolicyORM,
    NetworkPolicyPreviewResponse,
    NetworkPolicyResponse,
    NetworkRouteCreate,
    NetworkRouteMutationORM,
    NetworkRouteMutationResponse,
    NetworkRouteORM,
    NetworkRouteResponse,
    NetworkServiceCreate,
    NetworkServiceORM,
    NetworkServiceResponse,
    NetworkServiceResolvedResponse,
    NetworkServiceUpdate,
    PolicyState,
    PolicyDeploymentState,
    RelayRegionORM,
    RelayRegionResponse,
    RelayRegionUpsert,
    RESERVED_LINK_METADATA_KEYS,
    RouteMutationState,
    RouteState,
)
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.core.enums import NodeStatus


class NetworkNotFoundError(LookupError):
    pass


class NetworkConflictError(ValueError):
    pass


class NetworkPolicyDeploymentError(RuntimeError):
    """Provider/transaction failure with a durable deployment record."""

    def __init__(self, message: str, *, deployment_id: str | None = None) -> None:
        super().__init__(message)
        self.deployment_id = deployment_id


class NetworkRouteMutationError(RuntimeError):
    """Provider/transaction failure with a durable route mutation record."""

    def __init__(
        self,
        message: str,
        *,
        mutation_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.mutation_id = mutation_id
        self.error_code = error_code


class NetworkAuthorizationError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.utcnow()


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _json_dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _json_load(value: str, fallback: Any) -> Any:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback
    return parsed


def _public_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


NETWORK_ELIGIBLE_STATUSES = frozenset(
    {
        NodeStatus.ENABLED.value,
        NodeStatus.HEALTHY.value,
        NodeStatus.DEGRADED.value,
    }
)


def _node_status_value(node) -> str:
    status = getattr(node, "status", "")
    return status.value if hasattr(status, "value") else str(status)


class NetworkService:
    ROUTE_RECONCILIATION_LEASE = timedelta(minutes=5)

    def __init__(
        self,
        repo: NetworkRepository,
        node_repo: NodeRepository,
        route_publisher: Callable[[str, str, str, bool], Awaitable[Any]] | None = None,
        authoritative_resolver: Callable[..., Awaitable[list[NetworkServiceResolvedResponse]]] | None = None,
        *,
        allow_unmanaged_route_advertisement: bool = False,
    ) -> None:
        self.repo = repo
        self.node_repo = node_repo
        self.route_publisher = route_publisher
        self.authoritative_resolver = authoritative_resolver
        # Compatibility is opt-in for isolated low-level tests/import tools.
        # API-created routes must be backed by a connected site-gateway ticket.
        self.allow_unmanaged_route_advertisement = allow_unmanaged_route_advertisement

    async def require_node_eligible(
        self,
        node_id: str,
        *,
        allow_transient_down: bool = False,
    ) -> None:
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            raise NetworkNotFoundError(f"Node {node_id} not found")
        eligible_statuses = NETWORK_ELIGIBLE_STATUSES
        if allow_transient_down:
            # A managed installer temporarily replaces the legacy heartbeat
            # before it can finish binding its Overlay identity.  The node can
            # therefore be marked down while it is actively presenting the
            # node credential plus both one-time enrollment proofs.  Callers
            # may opt in only after verifying those stronger proofs; draft,
            # draining, and disabled nodes remain ineligible.
            eligible_statuses = eligible_statuses | {NodeStatus.DOWN.value}
        if _node_status_value(node) not in eligible_statuses:
            raise NetworkAuthorizationError("Node must be approved and enabled for network access")

    async def create_enrollment(
        self,
        *,
        node_id: str,
        provider: str,
        provider_key_id: str,
        expires_at: datetime,
    ) -> tuple[NetworkEnrollmentORM, str]:
        await self.require_node_eligible(node_id)
        binding_token = secrets.token_urlsafe(32)
        enrollment = NetworkEnrollmentORM(
            enrollment_id=_public_id("nenr"),
            node_id=node_id,
            provider=provider,
            provider_key_id=provider_key_id,
            binding_token_hash=hashlib.sha256(binding_token.encode()).hexdigest(),
            expires_at=_naive_utc(expires_at),
        )
        self.repo.add(enrollment)
        await self.repo.flush()
        return enrollment, binding_token

    async def bind_identity(
        self,
        *,
        node_id: str,
        payload: NetworkIdentityBind,
        observed_provider_key_id: str,
        allow_transient_down: bool = False,
    ) -> NetworkIdentityResponse:
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            raise NetworkNotFoundError(f"Node {node_id} not found")
        eligible_statuses = NETWORK_ELIGIBLE_STATUSES
        if allow_transient_down:
            eligible_statuses = eligible_statuses | {NodeStatus.DOWN.value}
        if _node_status_value(node) not in eligible_statuses:
            raise NetworkAuthorizationError("Node is not eligible to bind an Overlay identity")
        enrollment = await self.repo.enrollment(payload.enrollment_id, for_update=True)
        if enrollment is None:
            raise NetworkNotFoundError("Network enrollment not found")
        if enrollment.node_id != node_id or enrollment.provider != payload.provider:
            raise NetworkAuthorizationError("Network enrollment does not belong to this node")
        if enrollment.state == "bound" and enrollment.identity_id:
            existing = await self.repo.identity_for_provider_node(
                payload.provider, payload.provider_node_id
            )
            if existing and existing.identity_id == enrollment.identity_id:
                return self.identity_response(existing)
            raise NetworkConflictError("Network enrollment has already been consumed")
        if enrollment.state != "pending" or enrollment.expires_at <= _utcnow():
            raise NetworkAuthorizationError("Network enrollment is expired or inactive")
        binding_token = (
            payload.binding_token.get_secret_value()
            if hasattr(payload.binding_token, "get_secret_value")
            else str(payload.binding_token)
        )
        token_hash = hashlib.sha256(binding_token.encode()).hexdigest()
        if not secrets.compare_digest(token_hash, enrollment.binding_token_hash):
            raise NetworkAuthorizationError("Network enrollment binding token is invalid")
        if not observed_provider_key_id or not secrets.compare_digest(
            observed_provider_key_id, enrollment.provider_key_id
        ):
            raise NetworkAuthorizationError("Overlay node did not use the expected enrollment key")
        if not await self.repo.claim_pending_enrollment(
            enrollment.enrollment_id,
            now=_utcnow(),
        ):
            raise NetworkConflictError("Network enrollment was concurrently consumed")
        enrollment.state = "binding"

        existing = await self.repo.identity_for_provider_node(
            payload.provider, payload.provider_node_id
        )
        if existing and existing.node_id != node_id:
            raise NetworkConflictError("Overlay identity is already bound to another node")
        node_identities = await self.repo.identities(node_id=node_id, limit=1000)
        if any(
            item.provider == payload.provider
            and item.provider_node_id != payload.provider_node_id
            and item.state in {
                IdentityState.BOUND.value,
                IdentityState.REVOCATION_PENDING.value,
            }
            for item in node_identities
        ):
            raise NetworkConflictError(
                "Revoke the existing Overlay identity before binding a replacement"
            )
        now = _utcnow()
        if existing is None:
            existing = NetworkIdentityORM(
                identity_id=_public_id("nid"),
                node_id=node_id,
                provider=payload.provider,
                provider_node_id=payload.provider_node_id,
                bound_at=now,
            )
            self.repo.add(existing)
        existing.dns_name = payload.dns_name
        existing.addresses_json = _json_dump(payload.addresses)
        existing.state = IdentityState.BOUND.value
        existing.last_seen_at = now
        existing.expires_at = _naive_utc(payload.expires_at) if payload.expires_at else None
        existing.revoked_at = None
        # Trust-domain membership is assigned by the control plane, never by
        # node-supplied identity metadata. This deployment currently has one
        # authoritative Overlay domain; future domains need an owned registry.
        identity_metadata = {
            key: value
            for key, value in payload.metadata.items()
            if key not in {"trust_domain", "trust_domain_source"}
        }
        identity_metadata.update(
            {"trust_domain": "default", "trust_domain_source": "control_plane"}
        )
        existing.metadata_json = _json_dump(identity_metadata)
        await self.repo.flush()
        enrollment.state = "bound"
        enrollment.identity_id = existing.identity_id
        enrollment.completed_at = now
        await self.repo.flush()
        return self.identity_response(existing)

    async def bind_identity_direct(
        self,
        node_id: str,
        payload: NetworkIdentityBind,
    ) -> NetworkIdentityResponse:
        """Bind a node directly to an observed Overlay node without enrollment tickets."""
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            raise NetworkNotFoundError(f"Node {node_id} not found")
        if _node_status_value(node) not in (NETWORK_ELIGIBLE_STATUSES | {NodeStatus.DOWN.value}):
            raise NetworkAuthorizationError("Node is not eligible to bind an Overlay identity")
        existing = await self.repo.identity_for_provider_node(
            payload.provider, payload.provider_node_id
        )
        if existing and existing.node_id != node_id:
            raise NetworkConflictError("Overlay identity is already bound to another node")
        now = _utcnow()
        if existing is None:
            existing = NetworkIdentityORM(
                identity_id=_public_id("nid"),
                node_id=node_id,
                provider=payload.provider,
                provider_node_id=payload.provider_node_id,
                bound_at=now,
            )
            self.repo.add(existing)
        existing.dns_name = payload.dns_name
        existing.addresses_json = _json_dump(payload.addresses)
        existing.state = IdentityState.BOUND.value
        existing.last_seen_at = now
        existing.expires_at = _naive_utc(payload.expires_at) if payload.expires_at else None
        existing.revoked_at = None
        identity_metadata = {
            key: value
            for key, value in payload.metadata.items()
            if key not in {"trust_domain", "trust_domain_source"}
        }
        identity_metadata.update(
            {"trust_domain": "default", "trust_domain_source": "control_plane"}
        )
        existing.metadata_json = _json_dump(identity_metadata)
        await self.repo.flush()
        return self.identity_response(existing)

    async def revoke_identity(self, identity_id: str) -> NetworkIdentityResponse:
        identity = await self.repo.identity(identity_id)
        if identity is None:
            raise NetworkNotFoundError(f"Network identity {identity_id} not found")
        identity.state = IdentityState.REVOKED.value
        identity.revoked_at = _utcnow()
        await self.repo.flush()
        return self.identity_response(identity)

    async def mark_revocation_pending(
        self,
        identity_id: str,
        *,
        persist: bool = False,
    ) -> NetworkIdentityResponse:
        identity = await self.repo.identity(identity_id)
        if identity is None:
            raise NetworkNotFoundError(f"Network identity {identity_id} not found")
        identity.state = IdentityState.REVOCATION_PENDING.value
        await self.repo.flush()
        # Provider failure paths raise an HTTP error. Persist first so the
        # request rollback cannot erase the retry evidence.
        if persist:
            await self.repo.commit()
        return self.identity_response(identity)

    async def pending_enrollments(self, node_id: str):
        return await self.repo.enrollments(node_id=node_id)

    async def mark_enrollment_revocation_pending(
        self,
        enrollment_id: str,
        *,
        persist: bool = False,
    ) -> None:
        enrollment = await self.repo.enrollment(enrollment_id)
        if enrollment is None:
            raise NetworkNotFoundError("Network enrollment not found")
        enrollment.state = "revoke_pending"
        await self.repo.flush()
        if persist:
            await self.repo.commit()

    async def revoke_enrollment(self, enrollment_id: str) -> None:
        enrollment = await self.repo.enrollment(enrollment_id)
        if enrollment is None:
            raise NetworkNotFoundError("Network enrollment not found")
        enrollment.state = "revoked"
        enrollment.completed_at = _utcnow()
        await self.repo.flush()

    async def decommission_node_resources(self, node_id: str) -> None:
        await self.repo.decommission_node_resources(node_id)

    async def get_identity(self, identity_id: str) -> NetworkIdentityResponse:
        identity = await self.repo.identity(identity_id)
        if identity is None:
            raise NetworkNotFoundError(f"Network identity {identity_id} not found")
        return self.identity_response(identity)

    async def list_identities(
        self, *, node_id: str | None = None, limit: int = 500
    ) -> list[NetworkIdentityResponse]:
        return [
            self.identity_response(item)
            for item in await self.repo.identities(node_id=node_id, limit=limit)
        ]

    @staticmethod
    def identity_response(item: NetworkIdentityORM) -> NetworkIdentityResponse:
        return NetworkIdentityResponse(
            identity_id=item.identity_id,
            node_id=item.node_id,
            provider=item.provider,
            provider_node_id=item.provider_node_id,
            dns_name=item.dns_name,
            addresses=_json_load(item.addresses_json, []),
            state=item.state,
            bound_at=item.bound_at,
            last_seen_at=item.last_seen_at,
            expires_at=item.expires_at,
            revoked_at=item.revoked_at,
            metadata=_json_load(item.metadata_json, {}),
        )

    async def report_link(
        self,
        *,
        source_node_id: str,
        target_node_id: str,
        payload: NetworkLinkReport,
        _control_plane_metadata: dict[str, Any] | None = None,
    ) -> NetworkLinkResponse:
        if any(
            str(key).casefold() in RESERVED_LINK_METADATA_KEYS
            for key in payload.metadata
        ):
            raise NetworkAuthorizationError(
                "Link transport evidence is reserved for the control plane"
            )
        await self.require_node_eligible(source_node_id)
        if source_node_id == target_node_id:
            raise NetworkConflictError("A node cannot report a link to itself")
        target = await self.node_repo.get_by_node_id(target_node_id)
        if target is None:
            raise NetworkNotFoundError(f"Node {target_node_id} not found")
        if _node_status_value(target) not in NETWORK_ELIGIBLE_STATUSES:
            raise NetworkConflictError("Target node is not active for network telemetry")
        link = await self.repo.link_for_pair(source_node_id, target_node_id)
        observed_at = _naive_utc(payload.observed_at) if payload.observed_at else _utcnow()
        now = _utcnow()
        if observed_at < now - timedelta(minutes=10) or observed_at > now + timedelta(minutes=2):
            raise NetworkConflictError("Link observation timestamp is outside the accepted window")
        if link is not None and observed_at < link.observed_at:
            raise NetworkConflictError("Link observation is older than the stored sample")
        if link is None:
            link = NetworkLinkORM(
                link_id=_public_id("link"),
                source_node_id=source_node_id,
                target_node_id=target_node_id,
            )
            self.repo.add(link)
        link.path_type = payload.path_type.value
        link.relay_region = payload.relay_region
        link.endpoint = payload.endpoint
        link.rtt_ms = payload.rtt_ms
        link.jitter_ms = payload.jitter_ms
        link.packet_loss_pct = payload.packet_loss_pct
        link.mtu = payload.mtu
        link.throughput_mbps = payload.throughput_mbps
        link.successful = payload.successful
        link.observed_at = observed_at
        metadata = dict(payload.metadata)
        if _control_plane_metadata:
            metadata.update(_control_plane_metadata)
        link.metadata_json = _json_dump(metadata)
        await self.repo.flush()
        return self.link_response(link)

    async def report_provider_link(
        self,
        *,
        source_node_id: str,
        provider: str,
        provider_node_id: str,
        payload: NetworkLinkReport,
    ) -> NetworkLinkResponse:
        source_identities = await self.repo.identities(node_id=source_node_id, limit=1000)
        now = _utcnow()
        active_source_identities = [
            item
            for item in source_identities
            if (
                item.provider == provider
                and item.state == IdentityState.BOUND.value
                and (item.expires_at is None or item.expires_at > now)
            )
        ]
        if not active_source_identities:
            raise NetworkAuthorizationError(
                "Source node has no active identity for this Overlay provider"
            )
        if len(active_source_identities) != 1:
            raise NetworkAuthorizationError(
                "Source node Overlay identity evidence is ambiguous"
            )
        source_identity = active_source_identities[0]
        target = await self.repo.identity_for_provider_node(provider, provider_node_id)
        if (
            target is None
            or target.state != IdentityState.BOUND.value
            or (target.expires_at is not None and target.expires_at <= now)
        ):
            raise NetworkNotFoundError("Overlay peer is not bound to an active node")
        control_plane_metadata = None
        if provider == "headscale":
            assurance = "identity_bound_node_report"
            control_plane_metadata = {
                "control_plane_evidence": {
                    "schema": "vpsaggregation.overlay-transport/v1",
                    "provider": "headscale",
                    "overlay_transport": "wireguard",
                    "source_identity_id": source_identity.identity_id,
                    "target_identity_id": target.identity_id,
                    "assurance": assurance,
                },
                "transport_security": {
                    "protocol": "wireguard",
                    "asserted_by": "control_plane",
                    "assurance": assurance,
                    "packet_capture_verified": False,
                },
            }
        return await self.report_link(
            source_node_id=source_node_id,
            target_node_id=target.node_id,
            payload=payload,
            _control_plane_metadata=control_plane_metadata,
        )

    async def list_links(
        self, *, source_node_id: str | None = None, limit: int = 1000
    ) -> list[NetworkLinkResponse]:
        return [
            self.link_response(item)
            for item in await self.repo.links(source_node_id=source_node_id, limit=limit)
        ]

    @staticmethod
    def link_response(item: NetworkLinkORM) -> NetworkLinkResponse:
        return NetworkLinkResponse(
            link_id=item.link_id,
            source_node_id=item.source_node_id,
            target_node_id=item.target_node_id,
            path_type=item.path_type,
            relay_region=item.relay_region,
            endpoint=item.endpoint,
            rtt_ms=item.rtt_ms,
            jitter_ms=item.jitter_ms,
            packet_loss_pct=item.packet_loss_pct,
            mtu=item.mtu,
            throughput_mbps=item.throughput_mbps,
            successful=item.successful,
            observed_at=item.observed_at,
            metadata=_json_load(item.metadata_json, {}),
        )

    async def create_route(self, payload: NetworkRouteCreate) -> NetworkRouteResponse:
        node = await self.node_repo.get_by_node_id(payload.advertiser_node_id)
        if node is None:
            raise NetworkNotFoundError(f"Node {payload.advertiser_node_id} not found")
        if _node_status_value(node) not in NETWORK_ELIGIBLE_STATUSES:
            raise NetworkAuthorizationError("Route advertiser must be an active approved node")
        route_metadata = payload.metadata
        existing = await self.repo.active_route_by_intent(
            advertiser_node_id=payload.advertiser_node_id,
            site_id=payload.site_id,
            prefix=payload.prefix,
        )
        if existing is not None:
            return self.route_response(existing)
        route = NetworkRouteORM(
            route_id=_public_id("route"),
            prefix=payload.prefix,
            site_id=payload.site_id,
            advertiser_node_id=payload.advertiser_node_id,
            priority=payload.priority,
            is_exit_route=payload.is_exit_route,
            metadata_json=_json_dump(route_metadata),
        )
        self.repo.add(route)
        await self.repo.flush()
        return self.route_response(route)

    async def approve_route(
        self,
        route_id: str,
        *,
        actor: str,
        idempotency_key: str | None = None,
    ) -> NetworkRouteResponse:
        return await self.set_route_state(
            route_id,
            RouteState.APPROVED,
            actor=actor,
            publisher=self.route_publisher,
            idempotency_key=idempotency_key,
        )

    async def _route_provider_identity(self, route: NetworkRouteORM):
        now = _utcnow()
        for identity in await self.repo.identities(node_id=route.advertiser_node_id, limit=1000):
            if identity.state != IdentityState.BOUND.value:
                continue
            if identity.expires_at is not None and identity.expires_at <= now:
                continue
            return identity
        raise NetworkAuthorizationError(
            "Route advertiser has no active Overlay identity"
        )

    async def _validate_route_approval(self, route: NetworkRouteORM) -> None:
        candidate = ipaddress.ip_network(route.prefix)
        for existing in await self.repo.routes(state=RouteState.APPROVED.value, limit=5000):
            if existing.route_id == route.route_id:
                continue
            current = ipaddress.ip_network(existing.prefix)
            if candidate.version != current.version or not candidate.overlaps(current):
                continue
            same_ha_route = candidate == current and route.site_id == existing.site_id
            if not same_ha_route:
                raise NetworkConflictError(
                    f"Route {route.prefix} overlaps approved route {existing.prefix} from site {existing.site_id}"
                )

    @staticmethod
    def _route_operation(state: RouteState) -> str:
        return {
            RouteState.APPROVED: "approve",
            RouteState.WITHDRAWN: "withdraw",
            RouteState.REJECTED: "reject",
            RouteState.PENDING: "reset",
        }[state]

    @staticmethod
    def _route_mutation_key(
        route_id: str,
        state: RouteState,
        supplied: str | None,
    ) -> str:
        if supplied:
            return supplied
        raw = f"{route_id}:{state.value}:{uuid4().hex}"
        return f"auto:{hashlib.sha256(raw.encode()).hexdigest()}"

    @staticmethod
    def _safe_route_mutation_error(error_code: str) -> str:
        return {
            "database_commit_failed": "Database commit failed; route reconciliation is required",
            "provider_publish_failed": "Provider route publish failed",
            "provider_outcome_unknown": "Provider route outcome is unknown; read-back is required",
            "provider_readback_failed": "Provider route read-back failed",
            "provider_readback_mismatch": "Provider route read-back did not match the requested state",
            "provider_reconcile_failed": "Provider route reconciliation failed",
            "route_state_changed": "Local route state changed while the provider mutation was in flight",
            "route_authority_revoked": "Route advertiser authority was revoked before provider publish",
        }.get(error_code, "Route mutation failed")

    @staticmethod
    def _normalize_route_observation(
        value: Any,
        *,
        prefix: str,
        desired_enabled: bool,
    ) -> dict[str, Any]:
        """Validate a provider's exact approved-route read-back."""
        approved_routes: Sequence[Any] | None = None
        observed_enabled: bool | None = None
        if isinstance(value, bool):
            observed_enabled = value
        elif isinstance(value, Mapping):
            raw_routes = value.get("approved_routes", value.get("approvedRoutes"))
            if raw_routes is not None:
                approved_routes = raw_routes
            elif isinstance(value.get("enabled"), bool):
                observed_enabled = value["enabled"]
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            approved_routes = value
        if approved_routes is not None:
            if isinstance(approved_routes, (str, bytes, bytearray)) or len(approved_routes) > 256:
                raise NetworkRouteMutationError(
                    "provider returned an invalid route read-back",
                    error_code="provider_readback_mismatch",
                )
            normalized: list[str] = []
            try:
                for route in approved_routes:
                    if not isinstance(route, str) or len(route) > 64:
                        raise ValueError
                    canonical = str(ipaddress.ip_network(route, strict=True))
                    if canonical not in normalized:
                        normalized.append(canonical)
            except ValueError:
                raise NetworkRouteMutationError(
                    "provider returned an invalid route read-back",
                    error_code="provider_readback_mismatch",
                ) from None
            observed_enabled = prefix in normalized
            observation = {
                "approved_routes": sorted(normalized),
                "enabled": observed_enabled,
            }
        elif observed_enabled is not None:
            observation = {"enabled": observed_enabled}
        else:
            raise NetworkRouteMutationError(
                "provider did not return an exact route read-back",
                error_code="provider_readback_mismatch",
            )
        if observed_enabled is not desired_enabled:
            raise NetworkRouteMutationError(
                "provider route read-back does not match requested state",
                error_code="provider_readback_mismatch",
            )
        return observation

    async def _prepare_route_mutation(
        self,
        route_id: str,
        state: RouteState,
        *,
        actor: str,
        publisher: Callable[[str, str, str, bool], Awaitable[Any]] | None,
        idempotency_key: str | None,
        force_provider: bool = False,
    ) -> tuple[NetworkRouteORM, NetworkRouteMutationORM]:
        route = await self.repo.route(route_id, for_update=True)
        if route is None:
            raise NetworkNotFoundError(f"Network route {route_id} not found")
        guard = await self.repo.lock_route_mutation(route_id)
        requested_key = self._route_mutation_key(route_id, state, idempotency_key)
        prior = await self.repo.route_mutation_by_idempotency(
            requested_key, for_update=True
        )
        if prior is not None:
            if prior.route_id != route_id or prior.target_state != state.value:
                raise NetworkConflictError("Route mutation idempotency key was reused")
            if prior.status == RouteMutationState.COMPLETED.value:
                if route.state != state.value:
                    raise NetworkConflictError(
                        "Idempotent route mutation was superseded by a later state change"
                    )
                return route, prior
            raise NetworkConflictError(
                f"Route mutation {prior.mutation_id} is {prior.status}; reconcile before retrying"
            )
        if guard.active_mutation_id:
            raise NetworkConflictError(
                f"Route mutation {guard.active_mutation_id} requires reconciliation"
            )
        if state == RouteState.APPROVED:
            await self._validate_route_approval(route)

        desired_enabled = state == RouteState.APPROVED
        provider_required = force_provider or (
            route.state != state.value
            and (desired_enabled or route.state == RouteState.APPROVED.value)
        )
        identity = await self._route_provider_identity(route) if provider_required else None
        if provider_required and publisher is None:
            raise NetworkConflictError(
                "Route mutation requires provider publish and read-back"
            )
        now = _utcnow()
        mutation = NetworkRouteMutationORM(
            mutation_id=_public_id("nrm"),
            route_id=route.route_id,
            operation=self._route_operation(state),
            from_state=route.state,
            target_state=state.value,
            provider=identity.provider if identity is not None else "none",
            provider_node_id=identity.provider_node_id if identity is not None else "",
            prefix=route.prefix,
            desired_enabled=desired_enabled,
            provider_required=provider_required,
            status=RouteMutationState.PENDING.value,
            actor=actor,
            idempotency_key=requested_key,
            lease_token=uuid4().hex,
            lease_expires_at=now + self.ROUTE_RECONCILIATION_LEASE,
            created_at=now,
            updated_at=now,
        )
        self.repo.add(mutation)
        guard.active_mutation_id = mutation.mutation_id
        guard.updated_at = now
        await self.repo.flush()
        mutation_id = mutation.mutation_id
        try:
            # No provider call is allowed until this outbox row is durable.
            await self.repo.commit()
        except Exception as exc:
            await self._recover_route_mutation_state(
                mutation,
                RouteMutationState.FAILED.value,
                error_code="database_commit_failed",
                error_message=self._safe_route_mutation_error("database_commit_failed"),
                clear_guard=True,
            )
            raise NetworkRouteMutationError(
                "could not persist pending route mutation",
                mutation_id=mutation_id,
                error_code="database_commit_failed",
            ) from exc
        return route, mutation

    async def _persist_route_mutation_state(
        self,
        mutation: NetworkRouteMutationORM,
        state: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        clear_guard: bool = False,
    ) -> None:
        mutation.status = state
        mutation.updated_at = _utcnow()
        mutation.error_code = error_code
        mutation.error_message = (error_message or "")[:2000] or None
        if state == RouteMutationState.PROVIDER_APPLIED.value:
            mutation.provider_applied_at = mutation.provider_applied_at or _utcnow()
        elif state == RouteMutationState.COMPLETED.value:
            mutation.completed_at = mutation.completed_at or _utcnow()
            mutation.reconciled_at = mutation.reconciled_at or _utcnow()
        elif state == RouteMutationState.SUPERSEDED.value:
            mutation.completed_at = mutation.completed_at or _utcnow()
            mutation.reconciled_at = mutation.reconciled_at or _utcnow()
        elif state == RouteMutationState.RECONCILIATION_REQUIRED.value:
            mutation.reconciled_at = None
        # Keep ownership only across the short provider-applied -> local
        # completion boundary. Every settled/error state must be reclaimable.
        if state != RouteMutationState.PROVIDER_APPLIED.value:
            mutation.lease_token = None
            mutation.lease_expires_at = None
        if clear_guard:
            await self.repo.clear_route_mutation_lock(
                mutation.route_id, mutation.mutation_id
            )
        await self.repo.flush()
        await self.repo.commit()

    async def _recover_route_mutation_state(
        self,
        mutation: NetworkRouteMutationORM,
        state: str,
        *,
        error_code: str,
        error_message: str,
        include_provider_observation: bool = False,
        provider_applied: bool = False,
        clear_guard: bool = False,
    ) -> bool:
        recover = getattr(self.repo, "recover_route_mutation", None)
        if recover is None:
            return False
        values = mutation.__dict__
        mutation_id = values.get("mutation_id")
        if not mutation_id:
            return False
        try:
            return bool(
                await recover(
                    mutation_id,
                    state,
                    error_code=error_code,
                    error_message=error_message,
                    provider_revision=(
                        values.get("provider_revision") if include_provider_observation else None
                    ),
                    provider_observation_json=(
                        values.get("provider_observation_json")
                        if include_provider_observation
                        else None
                    ),
                    attempts=(values.get("attempts") if include_provider_observation else None),
                    provider_applied=provider_applied,
                    clear_guard=clear_guard,
                )
            )
        except Exception:
            return False

    async def _supersede_route_mutation(
        self,
        mutation: NetworkRouteMutationORM,
        *,
        error_code: str = "route_authority_revoked",
    ) -> None:
        """Settle a not-yet-published approval after lifecycle wins the race."""
        try:
            await self._persist_route_mutation_state(
                mutation,
                RouteMutationState.SUPERSEDED.value,
                error_code=error_code,
                error_message=self._safe_route_mutation_error(error_code),
                clear_guard=True,
            )
        except Exception:
            recovered = await self._recover_route_mutation_state(
                mutation,
                RouteMutationState.SUPERSEDED.value,
                error_code=error_code,
                error_message=self._safe_route_mutation_error(error_code),
                clear_guard=True,
            )
            if not recovered:
                raise

    async def _apply_route_provider_mutation(
        self,
        mutation: NetworkRouteMutationORM,
        publisher: Callable[[str, str, str, bool], Awaitable[Any]],
    ) -> None:
        await self._lock_route_provider_authority(mutation)
        mutation.attempts += 1
        result = await publisher(
            mutation.provider,
            mutation.provider_node_id,
            mutation.prefix,
            mutation.desired_enabled,
        )
        observation = self._normalize_route_observation(
            result,
            prefix=mutation.prefix,
            desired_enabled=mutation.desired_enabled,
        )
        mutation.provider_observation_json = _json_dump(observation)
        mutation.provider_revision = hashlib.sha256(
            mutation.provider_observation_json.encode()
        ).hexdigest()

    async def _lock_route_provider_authority(
        self,
        mutation: NetworkRouteMutationORM,
    ) -> NetworkRouteORM:
        """Pin node lifecycle authority across one provider route operation.

        Node/identity revocation locks the same Node row before snapshotting
        approved routes.  Holding it until the provider result is checkpointed
        gives a strict ordering: an approval either finishes first and is then
        withdrawn by lifecycle, or observes revoked authority and never reaches
        Headscale.  Withdrawals remain allowed after disable so cleanup cannot
        be blocked by the state it is repairing.
        """
        snapshot = await self.repo.route(mutation.route_id)
        if snapshot is None:
            raise NetworkRouteMutationError(
                "network route disappeared before provider publish",
                mutation_id=mutation.mutation_id,
                error_code="route_authority_revoked",
            )
        node = await self.node_repo.get_by_node_id_for_update(
            snapshot.advertiser_node_id
        )
        route = await self.repo.route(mutation.route_id, for_update=True)
        if node is None or route is None or route.state not in {
            mutation.from_state,
            mutation.target_state,
        }:
            raise NetworkRouteMutationError(
                "route authority changed before provider publish",
                mutation_id=mutation.mutation_id,
                error_code="route_authority_revoked",
            )
        if not mutation.desired_enabled:
            return route
        if _node_status_value(node) not in NETWORK_ELIGIBLE_STATUSES:
            raise NetworkRouteMutationError(
                "route advertiser is no longer eligible",
                mutation_id=mutation.mutation_id,
                error_code="route_authority_revoked",
            )
        try:
            identity = await self._route_provider_identity(route)
        except NetworkAuthorizationError as exc:
            raise NetworkRouteMutationError(
                "route advertiser no longer has provider authority",
                mutation_id=mutation.mutation_id,
                error_code="route_authority_revoked",
            ) from exc
        if (
            identity.provider != mutation.provider
            or identity.provider_node_id != mutation.provider_node_id
        ):
            raise NetworkRouteMutationError(
                "route provider identity changed before publish",
                mutation_id=mutation.mutation_id,
                error_code="route_authority_revoked",
            )
        return route

    async def _complete_route_mutation(
        self,
        mutation_id: str,
    ) -> NetworkRouteResponse:
        mutation = await self.repo.route_mutation(mutation_id, for_update=True)
        if mutation is None:
            raise NetworkNotFoundError(f"Route mutation {mutation_id} not found")
        route = await self.repo.route(mutation.route_id, for_update=True)
        if route is None:
            raise NetworkNotFoundError(f"Network route {mutation.route_id} not found")
        if route.state not in {mutation.from_state, mutation.target_state}:
            raise NetworkRouteMutationError(
                "local route state changed while provider mutation was in flight",
                mutation_id=mutation_id,
                error_code="route_state_changed",
            )
        if route.state != mutation.target_state:
            route.state = mutation.target_state
            route.updated_at = _utcnow()
            if mutation.target_state == RouteState.APPROVED.value:
                route.approved_by = mutation.actor
                route.approved_at = _utcnow()
        mutation.status = RouteMutationState.COMPLETED.value
        mutation.error_code = None
        mutation.error_message = None
        mutation.completed_at = _utcnow()
        mutation.reconciled_at = _utcnow()
        mutation.updated_at = _utcnow()
        mutation.lease_token = None
        mutation.lease_expires_at = None
        await self.repo.clear_route_mutation_lock(route.route_id, mutation.mutation_id)
        await self.repo.flush()
        await self.repo.commit()
        return self.route_response(route)

    async def set_route_state(
        self,
        route_id: str,
        state: RouteState,
        *,
        actor: str,
        publisher: Callable[[str, str, str, bool], Awaitable[Any]] | None = None,
        idempotency_key: str | None = None,
        _force_provider: bool = False,
    ) -> NetworkRouteResponse:
        publisher = publisher or self.route_publisher
        route, mutation = await self._prepare_route_mutation(
            route_id,
            state,
            actor=actor,
            publisher=publisher,
            idempotency_key=idempotency_key,
            force_provider=_force_provider,
        )
        mutation_id = mutation.mutation_id
        if mutation.status == RouteMutationState.COMPLETED.value:
            return self.route_response(route)
        try:
            if mutation.provider_required:
                assert publisher is not None
                await self._apply_route_provider_mutation(mutation, publisher)
            else:
                observation = {"enabled": mutation.desired_enabled, "provider_required": False}
                mutation.provider_observation_json = _json_dump(observation)
                mutation.provider_revision = hashlib.sha256(
                    mutation.provider_observation_json.encode()
                ).hexdigest()
        except Exception as exc:
            # Once the Provider call has started, a timeout or transport error
            # cannot prove that the mutation failed. Preserve the guard and
            # require an authoritative read-back before any replay.
            state_value = RouteMutationState.RECONCILIATION_REQUIRED.value
            error_code = (
                exc.error_code
                if isinstance(exc, NetworkRouteMutationError) and exc.error_code
                else "provider_outcome_unknown"
            )
            if error_code == "route_authority_revoked":
                await self._supersede_route_mutation(
                    mutation,
                    error_code=error_code,
                )
                raise NetworkRouteMutationError(
                    "route mutation was superseded by node lifecycle",
                    mutation_id=mutation_id,
                    error_code=error_code,
                ) from exc
            try:
                await self._persist_route_mutation_state(
                    mutation,
                    state_value,
                    error_code=error_code,
                    error_message=self._safe_route_mutation_error(error_code),
                    clear_guard=False,
                )
            except Exception:
                await self._recover_route_mutation_state(
                    mutation,
                    state_value,
                    error_code=error_code,
                    error_message=self._safe_route_mutation_error(error_code),
                    include_provider_observation=True,
                    clear_guard=False,
                )
            raise NetworkRouteMutationError(
                "provider route mutation failed",
                mutation_id=mutation_id,
                error_code=error_code,
            ) from exc
        try:
            # Provider success is committed independently from local route state.
            await self._persist_route_mutation_state(
                mutation,
                RouteMutationState.PROVIDER_APPLIED.value,
            )
            return await self._complete_route_mutation(mutation_id)
        except Exception as exc:
            error_code = (
                exc.error_code
                if isinstance(exc, NetworkRouteMutationError) and exc.error_code
                else "database_commit_failed"
            )
            await self._recover_route_mutation_state(
                mutation,
                RouteMutationState.RECONCILIATION_REQUIRED.value,
                error_code=error_code,
                error_message=self._safe_route_mutation_error(error_code),
                include_provider_observation=True,
                provider_applied=True,
                clear_guard=False,
            )
            raise NetworkRouteMutationError(
                "provider route mutation applied but local state requires reconciliation",
                mutation_id=mutation_id,
                error_code=error_code,
            ) from exc

    async def verify_route_authority(
        self,
        route_id: str,
        *,
        actor: str,
        publisher: Callable[[str, str, str, bool], Awaitable[Any]],
        readback: Callable[[str, str, str], Awaitable[Any]],
    ) -> dict[str, Any]:
        """Read one settled route from the Provider and repair exact drift.

        The read is intentionally performed before creating an outbox row. A
        consistent route causes no mutation. A mismatch is converged through
        the same durable provider-applied checkpoint as an Owner operation,
        so a worker crash never turns a repair into an untracked side effect.
        """
        route = await self.repo.route(route_id)
        if route is None:
            raise NetworkNotFoundError(f"Network route {route_id} not found")
        identity = await self._route_provider_identity(route)
        desired_enabled = route.state == RouteState.APPROVED.value
        observed = await readback(
            identity.provider,
            identity.provider_node_id,
            route.prefix,
        )
        try:
            observation = self._normalize_route_observation(
                observed,
                prefix=route.prefix,
                desired_enabled=desired_enabled,
            )
        except NetworkRouteMutationError as exc:
            if exc.error_code != "provider_readback_mismatch":
                raise
            repaired = await self.set_route_state(
                route.route_id,
                RouteState(route.state),
                actor=actor,
                publisher=publisher,
                # A fresh key is required if the same external drift happens
                # again after an earlier repair completed.
                idempotency_key=None,
                _force_provider=True,
            )
            mutations = await self.repo.route_mutations(
                route_id=route.route_id,
                limit=1,
            )
            return {
                "route_id": route.route_id,
                "status": "repaired",
                "desired_enabled": desired_enabled,
                "mutation_id": mutations[0].mutation_id if mutations else None,
                "state": repaired.state.value
                if hasattr(repaired.state, "value")
                else str(repaired.state),
            }
        return {
            "route_id": route.route_id,
            "status": "consistent",
            "desired_enabled": desired_enabled,
            "observation": observation,
        }

    async def reconcile_route_mutation(
        self,
        mutation_id: str,
        *,
        actor: str,
        publisher: Callable[[str, str, str, bool], Awaitable[Any]] | None = None,
        readback: Callable[[str, str, str], Awaitable[Any]] | None = None,
    ) -> NetworkRouteMutationResponse:
        """Converge one route outbox row without replaying a confirmed publish."""
        mutation = await self.repo.route_mutation(mutation_id)
        if mutation is None:
            raise NetworkNotFoundError(f"Route mutation {mutation_id} not found")
        if mutation.status in {
            RouteMutationState.COMPLETED.value,
            RouteMutationState.SUPERSEDED.value,
        }:
            return self.route_mutation_response(mutation)
        route = await self.repo.route(mutation.route_id, for_update=True)
        if route is None:
            raise NetworkNotFoundError(f"Network route {mutation.route_id} not found")
        guard = await self.repo.lock_route_mutation(mutation.route_id)
        mutation = await self.repo.route_mutation(mutation_id, for_update=True)
        if mutation is None:
            raise NetworkNotFoundError(f"Route mutation {mutation_id} not found")
        if route.state not in {mutation.from_state, mutation.target_state}:
            if mutation.desired_enabled and route.state in {
                RouteState.WITHDRAWN.value,
                RouteState.REJECTED.value,
            }:
                await self._supersede_route_mutation(mutation)
                settled = await self.repo.route_mutation(mutation_id)
                if settled is None:
                    raise NetworkNotFoundError(
                        f"Route mutation {mutation_id} not found"
                    )
                return self.route_mutation_response(settled)
            raise NetworkConflictError(
                "Route mutation was superseded by a later state change"
            )
        if guard.active_mutation_id not in {None, mutation_id}:
            raise NetworkConflictError(
                f"Route mutation {guard.active_mutation_id} is already active"
            )
        guard.active_mutation_id = mutation_id
        guard.updated_at = _utcnow()
        lease_token = uuid4().hex
        lease_now = _utcnow()
        if not await self.repo.claim_route_mutation(
            mutation_id,
            lease_token=lease_token,
            now=lease_now,
            lease_expires_at=lease_now + self.ROUTE_RECONCILIATION_LEASE,
        ):
            raise NetworkConflictError(
                "Route mutation is already being reconciled by another replica"
            )
        # claim_route_mutation deliberately avoids synchronizing the identity
        # map; mirror the CAS result so later settlement reliably clears it.
        mutation.lease_token = lease_token
        mutation.lease_expires_at = lease_now + self.ROUTE_RECONCILIATION_LEASE
        await self.repo.flush()
        try:
            # Persist the reconciliation claim before another provider call.
            await self.repo.commit()
        except Exception as exc:
            await self._recover_route_mutation_state(
                mutation,
                RouteMutationState.RECONCILIATION_REQUIRED.value,
                error_code="database_commit_failed",
                error_message=self._safe_route_mutation_error("database_commit_failed"),
                include_provider_observation=True,
                provider_applied=mutation.provider_applied_at is not None,
                clear_guard=False,
            )
            raise NetworkRouteMutationError(
                "could not persist route reconciliation claim",
                mutation_id=mutation_id,
                error_code="database_commit_failed",
            ) from exc

        if mutation.provider_required:
            try:
                await self._lock_route_provider_authority(mutation)
            except NetworkRouteMutationError as exc:
                if exc.error_code != "route_authority_revoked":
                    raise
                await self._supersede_route_mutation(
                    mutation,
                    error_code=exc.error_code,
                )
                settled = await self.repo.route_mutation(mutation_id)
                if settled is None:
                    raise NetworkNotFoundError(
                        f"Route mutation {mutation_id} not found"
                    )
                return self.route_mutation_response(settled)
            provider_matches = False
            if readback is not None:
                try:
                    observed = await readback(
                        mutation.provider,
                        mutation.provider_node_id,
                        mutation.prefix,
                    )
                    observation = self._normalize_route_observation(
                        observed,
                        prefix=mutation.prefix,
                        desired_enabled=mutation.desired_enabled,
                    )
                    mutation.provider_observation_json = _json_dump(observation)
                    mutation.provider_revision = hashlib.sha256(
                        mutation.provider_observation_json.encode()
                    ).hexdigest()
                    provider_matches = True
                except NetworkRouteMutationError:
                    # A definite mismatch is safe to repair with the idempotent
                    # set-route operation below.
                    provider_matches = False
                except Exception as exc:
                    error_code = "provider_readback_failed"
                    try:
                        await self._persist_route_mutation_state(
                            mutation,
                            RouteMutationState.RECONCILIATION_REQUIRED.value,
                            error_code=error_code,
                            error_message=self._safe_route_mutation_error(error_code),
                        )
                    except Exception:
                        await self._recover_route_mutation_state(
                            mutation,
                            RouteMutationState.RECONCILIATION_REQUIRED.value,
                            error_code=error_code,
                            error_message=self._safe_route_mutation_error(error_code),
                            include_provider_observation=True,
                            provider_applied=mutation.provider_applied_at is not None,
                        )
                    raise NetworkRouteMutationError(
                        "provider route read-back failed",
                        mutation_id=mutation_id,
                        error_code=error_code,
                    ) from exc
            else:
                error_code = "provider_readback_failed"
                try:
                    await self._persist_route_mutation_state(
                        mutation,
                        RouteMutationState.RECONCILIATION_REQUIRED.value,
                        error_code=error_code,
                        error_message=self._safe_route_mutation_error(error_code),
                    )
                except Exception:
                    await self._recover_route_mutation_state(
                        mutation,
                        RouteMutationState.RECONCILIATION_REQUIRED.value,
                        error_code=error_code,
                        error_message=self._safe_route_mutation_error(error_code),
                        include_provider_observation=True,
                        provider_applied=mutation.provider_applied_at is not None,
                    )
                raise NetworkRouteMutationError(
                    "provider read-back is required before replaying or finalizing a route",
                    mutation_id=mutation_id,
                    error_code=error_code,
                )
            if not provider_matches:
                if publisher is None:
                    error_code = "provider_reconcile_failed"
                    try:
                        await self._persist_route_mutation_state(
                            mutation,
                            RouteMutationState.RECONCILIATION_REQUIRED.value,
                            error_code=error_code,
                            error_message=self._safe_route_mutation_error(error_code),
                        )
                    except Exception:
                        await self._recover_route_mutation_state(
                            mutation,
                            RouteMutationState.RECONCILIATION_REQUIRED.value,
                            error_code=error_code,
                            error_message=self._safe_route_mutation_error(error_code),
                            include_provider_observation=True,
                            provider_applied=mutation.provider_applied_at is not None,
                        )
                    raise NetworkRouteMutationError(
                        "provider publisher is required for route reconciliation",
                        mutation_id=mutation_id,
                        error_code=error_code,
                    )
                try:
                    await self._apply_route_provider_mutation(mutation, publisher)
                except Exception as exc:
                    error_code = (
                        exc.error_code
                        if isinstance(exc, NetworkRouteMutationError) and exc.error_code
                        else "provider_reconcile_failed"
                    )
                    try:
                        await self._persist_route_mutation_state(
                            mutation,
                            RouteMutationState.RECONCILIATION_REQUIRED.value,
                            error_code=error_code,
                            error_message=self._safe_route_mutation_error(error_code),
                        )
                    except Exception:
                        await self._recover_route_mutation_state(
                            mutation,
                            RouteMutationState.RECONCILIATION_REQUIRED.value,
                            error_code=error_code,
                            error_message=self._safe_route_mutation_error(error_code),
                            include_provider_observation=True,
                        )
                    raise NetworkRouteMutationError(
                        "provider route reconciliation failed",
                        mutation_id=mutation_id,
                        error_code=error_code,
                    ) from exc
        else:
            observation = {"enabled": mutation.desired_enabled, "provider_required": False}
            mutation.provider_observation_json = _json_dump(observation)
            mutation.provider_revision = hashlib.sha256(
                mutation.provider_observation_json.encode()
            ).hexdigest()

        try:
            await self._persist_route_mutation_state(
                mutation,
                RouteMutationState.PROVIDER_APPLIED.value,
            )
            await self._complete_route_mutation(mutation_id)
        except Exception as exc:
            error_code = (
                exc.error_code
                if isinstance(exc, NetworkRouteMutationError) and exc.error_code
                else "database_commit_failed"
            )
            await self._recover_route_mutation_state(
                mutation,
                RouteMutationState.RECONCILIATION_REQUIRED.value,
                error_code=error_code,
                error_message=self._safe_route_mutation_error(error_code),
                include_provider_observation=True,
                provider_applied=True,
            )
            raise NetworkRouteMutationError(
                "route reconciliation requires another database retry",
                mutation_id=mutation_id,
                error_code=error_code,
            ) from exc
        refreshed = await self.repo.route_mutation(mutation_id)
        if refreshed is None:
            raise NetworkNotFoundError(f"Route mutation {mutation_id} not found")
        return self.route_mutation_response(refreshed)

    async def get_route_mutation(
        self, mutation_id: str
    ) -> NetworkRouteMutationResponse:
        mutation = await self.repo.route_mutation(mutation_id)
        if mutation is None:
            raise NetworkNotFoundError(f"Route mutation {mutation_id} not found")
        return self.route_mutation_response(mutation)

    async def list_route_mutations(
        self,
        *,
        status: str | None = None,
        route_id: str | None = None,
        limit: int = 100,
    ) -> list[NetworkRouteMutationResponse]:
        return [
            self.route_mutation_response(item)
            for item in await self.repo.route_mutations(
                status=status, route_id=route_id, limit=limit
            )
        ]

    async def list_routes(
        self, *, state: RouteState | None = None, limit: int = 500
    ) -> list[NetworkRouteResponse]:
        return [
            self.route_response(item)
            for item in await self.repo.routes(state=state.value if state else None, limit=limit)
        ]

    @staticmethod
    def route_response(item: NetworkRouteORM) -> NetworkRouteResponse:
        return NetworkRouteResponse(
            route_id=item.route_id,
            prefix=item.prefix,
            site_id=item.site_id,
            advertiser_node_id=item.advertiser_node_id,
            state=item.state,
            priority=item.priority,
            is_exit_route=item.is_exit_route,
            approved_by=item.approved_by,
            approved_at=item.approved_at,
            created_at=item.created_at,
            updated_at=item.updated_at,
            metadata=_json_load(item.metadata_json, {}),
        )

    @staticmethod
    def route_mutation_response(
        item: NetworkRouteMutationORM,
    ) -> NetworkRouteMutationResponse:
        return NetworkRouteMutationResponse(
            mutation_id=item.mutation_id,
            route_id=item.route_id,
            operation=item.operation,
            from_state=item.from_state,
            target_state=item.target_state,
            provider=item.provider,
            provider_node_id=item.provider_node_id,
            prefix=item.prefix,
            desired_enabled=item.desired_enabled,
            provider_required=item.provider_required,
            status=item.status,
            actor=item.actor,
            idempotency_key=item.idempotency_key,
            provider_revision=item.provider_revision,
            provider_observation=(
                _json_load(item.provider_observation_json, {})
                if item.provider_observation_json
                else None
            ),
            error_code=item.error_code,
            error_message=item.error_message,
            attempts=item.attempts,
            created_at=item.created_at,
            updated_at=item.updated_at,
            provider_applied_at=item.provider_applied_at,
            completed_at=item.completed_at,
            reconciled_at=item.reconciled_at,
        )

    async def upsert_relay(self, payload: RelayRegionUpsert) -> RelayRegionResponse:
        relay = await self.repo.relay(payload.relay_id) if payload.relay_id else None
        if payload.node_id:
            node = await self.node_repo.get_by_node_id(payload.node_id)
            if node is None:
                raise NetworkNotFoundError(f"Node {payload.node_id} not found")
            if _node_status_value(node) not in NETWORK_ELIGIBLE_STATUSES:
                raise NetworkAuthorizationError("Relay node must be active and approved")
        if relay is None:
            relay = RelayRegionORM(relay_id=payload.relay_id or _public_id("relay"))
            self.repo.add(relay)
        relay.region_code = payload.region_code.lower()
        relay.node_id = payload.node_id
        relay.endpoint = payload.endpoint
        relay.state = payload.state.value
        relay.capacity_mbps = payload.capacity_mbps
        relay.active_sessions = payload.active_sessions
        relay.current_throughput_mbps = payload.current_throughput_mbps
        relay.last_seen_at = _utcnow()
        relay.metadata_json = _json_dump(payload.metadata)
        await self.repo.flush()
        return self.relay_response(relay)

    async def list_relays(self, limit: int = 500) -> list[RelayRegionResponse]:
        return [self.relay_response(item) for item in await self.repo.relays(limit)]

    @staticmethod
    def relay_response(item: RelayRegionORM) -> RelayRegionResponse:
        return RelayRegionResponse(
            relay_id=item.relay_id,
            region_code=item.region_code,
            node_id=item.node_id,
            endpoint=item.endpoint,
            state=item.state,
            capacity_mbps=item.capacity_mbps,
            active_sessions=item.active_sessions,
            current_throughput_mbps=item.current_throughput_mbps,
            last_seen_at=item.last_seen_at,
            metadata=_json_load(item.metadata_json, {}),
        )

    async def create_service(self, payload: NetworkServiceCreate) -> NetworkServiceResponse:
        if payload.required_posture and not payload.connector_group:
            raise NetworkConflictError("Posture-gated services require a connector_group")
        if payload.target_node_id:
            node = await self.node_repo.get_by_node_id(payload.target_node_id)
            if node is None:
                raise NetworkNotFoundError(f"Node {payload.target_node_id} not found")
            if _node_status_value(node) not in NETWORK_ELIGIBLE_STATUSES:
                raise NetworkConflictError("Service target must be an active approved node")
        target_host = payload.target_host
        if payload.target_node_id and not target_host:
            target_host = await self._private_host_for_node(payload.target_node_id)
        service = NetworkServiceORM(
            service_id=_public_id("svc"),
            name=payload.name,
            trust_domain=payload.trust_domain,
            protocol=payload.protocol,
            target_node_id=payload.target_node_id,
            target_host=target_host,
            port_start=payload.port_start,
            port_end=payload.port_end or payload.port_start,
            state=payload.state.value,
            allowed_principals_json=_json_dump(payload.allowed_principals),
            required_posture_json=_json_dump(payload.required_posture),
            connector_group=payload.connector_group,
            metadata_json=_json_dump(payload.metadata),
        )
        self.repo.add(service)
        await self.repo.flush()
        return self.service_response(service)

    async def _private_host_for_node(self, node_id: str) -> str:
        identities = await self.repo.identities(node_id=node_id, limit=1000)
        now = _utcnow()
        for identity in identities:
            if identity.state != IdentityState.BOUND.value:
                continue
            if identity.expires_at is not None and identity.expires_at <= now:
                continue
            if identity.dns_name:
                return identity.dns_name.rstrip(".")
            addresses = _json_load(identity.addresses_json, [])
            if addresses:
                return addresses[0]
        raise NetworkConflictError(
            "Target node has no active Overlay identity; provide an explicit connector host"
        )

    async def update_service(
        self,
        service_id: str,
        payload: NetworkServiceUpdate,
    ) -> NetworkServiceResponse:
        item = await self.repo.service(service_id)
        if item is None:
            raise NetworkNotFoundError(f"Network service {service_id} not found")
        values = payload.model_dump(exclude_unset=True)
        if not values:
            return self.service_response(item)
        effective_posture = (
            payload.required_posture
            if payload.required_posture is not None
            else _json_load(item.required_posture_json, {})
        )
        effective_connector = (
            payload.connector_group
            if "connector_group" in values
            else item.connector_group
        )
        if effective_posture and not effective_connector:
            raise NetworkConflictError("Posture-gated services require a connector_group")
        if payload.target_node_id is not None:
            node = await self.node_repo.get_by_node_id(payload.target_node_id)
            if node is None:
                raise NetworkNotFoundError(f"Node {payload.target_node_id} not found")
            if _node_status_value(node) not in NETWORK_ELIGIBLE_STATUSES:
                raise NetworkConflictError("Service target must be an active approved node")
            item.target_node_id = payload.target_node_id
            item.target_host = payload.target_host or await self._private_host_for_node(
                payload.target_node_id
            )
        elif "target_host" in values:
            if not payload.target_host:
                raise NetworkConflictError("target_host cannot be cleared without a target node")
            item.target_host = payload.target_host
        for name in ("protocol", "port_start", "port_end", "connector_group"):
            if name in values:
                setattr(item, name, values[name])
        if payload.state is not None:
            item.state = payload.state.value
        if payload.allowed_principals is not None:
            item.allowed_principals_json = _json_dump(payload.allowed_principals)
        if payload.required_posture is not None:
            item.required_posture_json = _json_dump(payload.required_posture)
        if payload.metadata is not None:
            item.metadata_json = _json_dump(payload.metadata)
        if item.port_end < item.port_start:
            raise NetworkConflictError("port_end must be greater than or equal to port_start")
        item.updated_at = _utcnow()
        await self.repo.flush()
        return self.service_response(item)

    async def resolve_services_for_node(
        self,
        node_id: str,
        *,
        trust_domain: str = "default",
        limit: int = 500,
    ) -> list[NetworkServiceResolvedResponse]:
        if self.authoritative_resolver is not None:
            return await self.authoritative_resolver(
                node_id,
                trust_domain=trust_domain,
                limit=limit,
            )
        raise NetworkAuthorizationError(
            "Authoritative enterprise service resolver is not configured"
        )

    async def list_services(
        self, *, trust_domain: str | None = None, limit: int = 500
    ) -> list[NetworkServiceResponse]:
        return [
            self.service_response(item)
            for item in await self.repo.services(trust_domain=trust_domain, limit=limit)
        ]

    @staticmethod
    def service_response(item: NetworkServiceORM) -> NetworkServiceResponse:
        return NetworkServiceResponse(
            service_id=item.service_id,
            name=item.name,
            trust_domain=item.trust_domain,
            protocol=item.protocol,
            target_node_id=item.target_node_id,
            target_host=item.target_host,
            port_start=item.port_start,
            port_end=item.port_end,
            state=item.state,
            allowed_principals=_json_load(item.allowed_principals_json, []),
            required_posture=_json_load(item.required_posture_json, {}),
            connector_group=item.connector_group,
            created_at=item.created_at,
            updated_at=item.updated_at,
            metadata=_json_load(item.metadata_json, {}),
        )

    async def create_policy_candidate(
        self, payload: NetworkPolicyCreate, *, actor: str
    ) -> NetworkPolicyResponse:
        source = payload.model_dump(mode="json", exclude_none=True)
        grants: list[dict[str, Any]] = []
        for rule in payload.rules:
            grant: dict[str, Any] = {
                "src": rule.subjects,
                "dst": rule.destinations,
                "ip": rule.ports,
            }
            if rule.via:
                grant["via"] = rule.via
            grants.append(grant)
        compiled = {
            "groups": payload.groups,
            "tagOwners": payload.tag_owners,
            "grants": grants,
        }
        canonical = _json_dump(source)
        policy_id = _public_id("npol")
        version = await self.repo.next_policy_version(payload.name)
        policy = NetworkPolicyORM(
            policy_id=policy_id,
            name=payload.name,
            version=version,
            state=PolicyState.CANDIDATE.value,
            revision=hashlib.sha256(
                _json_dump(
                    {"policy_id": policy_id, "version": version, "source": source}
                ).encode()
            ).hexdigest(),
            source_json=canonical,
            compiled_json=_json_dump(compiled),
            created_by=actor,
            notes=payload.notes,
        )
        self.repo.add(policy)
        await self.repo.flush()
        await self._audit(policy, "create_candidate", actor, {"revision": policy.revision})
        return self.policy_response(policy)

    async def preview_policy(
        self,
        policy_id: str,
        *,
        provider: str = "headscale",
        publish_mode: str = "file",
        validation_status: str = "not_run",
        publish_ready: bool = False,
    ) -> NetworkPolicyPreviewResponse:
        policy = await self.repo.policy(policy_id)
        if policy is None:
            raise NetworkNotFoundError(f"Network policy {policy_id} not found")
        current = await self.repo.active_policy()
        before = _json_load(current.compiled_json, {"grants": []}) if current else {"grants": []}
        artifact = _json_load(policy.compiled_json, {"grants": []})
        before_lines = json.dumps(before, indent=2, sort_keys=True).splitlines()
        after_lines = json.dumps(artifact, indent=2, sort_keys=True).splitlines()
        diff = list(
            difflib.unified_diff(
                before_lines,
                after_lines,
                fromfile=current.revision if current else "no-active-policy",
                tofile=policy.revision,
                lineterm="",
            )
        )
        return NetworkPolicyPreviewResponse(
            candidate=self.policy_response(policy),
            active_policy_id=current.policy_id if current else None,
            active_revision=current.revision if current else None,
            artifact=artifact,
            unified_diff=diff,
            provider=provider,
            publish_mode=publish_mode,
            validation_status=validation_status,
            publish_ready=publish_ready,
        )

    @staticmethod
    def _require_expected_revision(
        current: NetworkPolicyORM | None,
        expected_active_revision: str | None,
    ) -> None:
        observed = current.revision if current else None
        if observed != expected_active_revision:
            raise NetworkConflictError(
                "Active policy revision changed; fetch a new preview before publishing"
            )

    async def _activate_policy_legacy(
        self,
        policy_id: str,
        *,
        actor: str,
        expected_active_revision: str | None,
        publisher: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> NetworkPolicyResponse:
        await self.repo.lock_policy_activation()
        policy = await self.repo.policy(policy_id, for_update=True)
        if policy is None:
            raise NetworkNotFoundError(f"Network policy {policy_id} not found")
        if policy.state not in {PolicyState.CANDIDATE.value, PolicyState.SUPERSEDED.value}:
            raise NetworkConflictError("Only candidate or superseded policy versions can be activated")
        current = await self.repo.active_policy(for_update=True)
        self._require_expected_revision(current, expected_active_revision)
        if publisher is not None:
            await publisher(_json_load(policy.compiled_json, {"grants": []}))
        if current and current.policy_id != policy.policy_id:
            current.state = PolicyState.SUPERSEDED.value
            await self.repo.flush()
        policy.state = PolicyState.ACTIVE.value
        policy.activated_at = _utcnow()
        await self.repo.flush()
        await self._audit(
            policy,
            "activate",
            actor,
            {"previous_policy_id": current.policy_id if current else None},
        )
        return self.policy_response(policy)

    async def _rollback_policy_legacy(
        self,
        target_policy_id: str,
        *,
        actor: str,
        expected_active_revision: str | None,
        publisher: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> NetworkPolicyResponse:
        await self.repo.lock_policy_activation()
        target = await self.repo.policy(target_policy_id, for_update=True)
        if target is None:
            raise NetworkNotFoundError(f"Network policy {target_policy_id} not found")
        if target.state not in {
            PolicyState.ACTIVE.value,
            PolicyState.SUPERSEDED.value,
            PolicyState.ROLLED_BACK.value,
        }:
            raise NetworkConflictError("Rollback target must have been active previously")
        current = await self.repo.active_policy(for_update=True)
        self._require_expected_revision(current, expected_active_revision)
        if current and current.policy_id == target.policy_id:
            return self.policy_response(target)
        if publisher is not None:
            await publisher(_json_load(target.compiled_json, {"grants": []}))
        if current:
            current.state = PolicyState.ROLLED_BACK.value
            await self.repo.flush()
        target.state = PolicyState.ACTIVE.value
        target.activated_at = _utcnow()
        await self.repo.flush()
        await self._audit(
            target,
            "rollback",
            actor,
            {"rolled_back_policy_id": current.policy_id if current else None},
        )
        return self.policy_response(target)

    @staticmethod
    def _deployment_artifact(value: Any) -> dict[str, Any]:
        """Normalize and bound a provider policy readback document."""
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError, UnicodeError):
                raise NetworkPolicyDeploymentError("provider returned invalid policy JSON") from None
        if isinstance(value, Mapping) and not isinstance(value, dict):
            value = dict(value)
        if not isinstance(value, dict):
            raise NetworkPolicyDeploymentError("provider did not return a policy document")
        try:
            encoded = _json_dump(value)
        except (TypeError, ValueError):
            raise NetworkPolicyDeploymentError("provider returned a non-JSON policy document") from None
        if len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
            raise NetworkPolicyDeploymentError("provider policy readback is too large")
        return value

    @staticmethod
    def _artifact_revision(artifact: dict[str, Any]) -> str:
        return hashlib.sha256(_json_dump(artifact).encode()).hexdigest()

    @staticmethod
    def _safe_deployment_error(error_code: str) -> str:
        return {
            "database_commit_failed": "Database commit failed; reconciliation is required",
            "provider_publish_failed": "Provider policy publish failed",
            "provider_readback_mismatch": "Provider policy readback did not match the requested artifact",
            "provider_reconcile_failed": "Provider policy reconciliation failed",
        }.get(error_code, "Policy deployment failed")

    @staticmethod
    def _deployment_key(
        operation: str,
        policy_id: str,
        expected_active_revision: str | None,
        supplied: str | None,
    ) -> str:
        if supplied:
            return supplied
        raw = f"{operation}:{policy_id}:{expected_active_revision or 'none'}:{uuid4().hex}"
        return f"auto:{hashlib.sha256(raw.encode()).hexdigest()}"

    async def _persist_deployment_state(
        self,
        deployment: NetworkPolicyDeploymentORM,
        state: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        clear_guard: bool = True,
        commit: bool = True,
    ) -> None:
        deployment.status = state
        deployment.updated_at = _utcnow()
        deployment.error_code = error_code
        deployment.error_message = (error_message or "")[:2000] or None
        if state == PolicyDeploymentState.PROVIDER_APPLIED.value:
            deployment.provider_applied_at = deployment.provider_applied_at or _utcnow()
        elif state == PolicyDeploymentState.COMPLETED.value:
            deployment.completed_at = deployment.completed_at or _utcnow()
            deployment.reconciled_at = _utcnow()
        elif state == PolicyDeploymentState.RECONCILIATION_REQUIRED.value:
            deployment.reconciled_at = None
        if clear_guard:
            await self.repo.clear_policy_activation_lock(deployment.deployment_id)
        await self.repo.flush()
        if commit:
            await self.repo.commit()

    async def _recover_deployment_state(
        self,
        deployment: NetworkPolicyDeploymentORM,
        state: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        include_provider_observation: bool = False,
        clear_guard: bool = True,
    ) -> bool:
        recover = getattr(self.repo, "recover_policy_deployment", None)
        if recover is None:
            return False
        try:
            # Read the SQLAlchemy identity map directly.  After a failed
            # commit scalar attributes may be expired and normal attribute
            # access would attempt async IO outside a greenlet.
            values = deployment.__dict__
            deployment_id = values.get("deployment_id")
            if not deployment_id:
                return False
            return bool(
                await recover(
                    deployment_id,
                    state,
                    error_code=error_code,
                    error_message=error_message,
                    provider_revision=(values.get("provider_revision") if include_provider_observation else None),
                    provider_artifact_json=(
                        values.get("provider_artifact_json") if include_provider_observation else None
                    ),
                    attempts=(values.get("attempts") if include_provider_observation else None),
                    clear_guard=clear_guard,
                )
            )
        except Exception:
            return False

    async def _prepare_policy_deployment(
        self,
        policy_id: str,
        *,
        operation: str,
        actor: str,
        expected_active_revision: str | None,
        provider: str,
        idempotency_key: str | None,
    ) -> tuple[NetworkPolicyORM, NetworkPolicyORM | None, NetworkPolicyDeploymentORM]:
        guard = await self.repo.lock_policy_activation()
        policy = await self.repo.policy(policy_id, for_update=True)
        if policy is None:
            raise NetworkNotFoundError(f"Network policy {policy_id} not found")
        if operation == "activate" and policy.state not in {
            PolicyState.CANDIDATE.value,
            PolicyState.SUPERSEDED.value,
        }:
            raise NetworkConflictError("Only candidate or superseded policy versions can be activated")
        if operation == "rollback" and policy.state not in {
            PolicyState.ACTIVE.value,
            PolicyState.SUPERSEDED.value,
            PolicyState.ROLLED_BACK.value,
        }:
            raise NetworkConflictError("Rollback target must have been active previously")
        current = await self.repo.active_policy(for_update=True)
        self._require_expected_revision(current, expected_active_revision)

        requested_key = self._deployment_key(
            operation, policy.policy_id, expected_active_revision, idempotency_key
        )
        prior = await self.repo.deployment_by_idempotency(requested_key, for_update=True)
        if prior is not None:
            if prior.status == PolicyDeploymentState.COMPLETED.value:
                return policy, current, prior
            raise NetworkConflictError(
                f"Policy deployment {prior.deployment_id} is {prior.status}; reconcile before retrying"
            )

        if operation == "rollback" and current and current.policy_id == policy.policy_id:
            # Idempotent no-op rollback still leaves an auditable completed row.
            now = _utcnow()
            deployment = NetworkPolicyDeploymentORM(
                deployment_id=_public_id("npd"),
                policy_id=policy.policy_id,
                operation=operation,
                provider=provider,
                policy_revision=policy.revision,
                expected_active_revision=expected_active_revision,
                artifact_json=_json_dump(_json_load(policy.compiled_json, {"grants": []})),
                status=PolicyDeploymentState.COMPLETED.value,
                actor=actor,
                idempotency_key=requested_key,
                created_at=now,
                updated_at=now,
                completed_at=now,
                reconciled_at=now,
            )
            self.repo.add(deployment)
            guard.active_deployment_id = deployment.deployment_id
            await self.repo.flush()
            guard.active_deployment_id = None
            await self.repo.flush()
            return policy, current, deployment

        existing = await self.repo.active_deployment(for_update=True)
        if existing is not None:
            raise NetworkConflictError(
                f"Policy deployment {existing.deployment_id} requires reconciliation"
            )
        deployment = NetworkPolicyDeploymentORM(
            deployment_id=_public_id("npd"),
            policy_id=policy.policy_id,
            operation=operation,
            provider=provider,
            policy_revision=policy.revision,
            expected_active_revision=expected_active_revision,
            artifact_json=_json_dump(_json_load(policy.compiled_json, {"grants": []})),
            status=PolicyDeploymentState.PENDING.value,
            actor=actor,
            idempotency_key=requested_key,
            created_at=_utcnow(),
            updated_at=_utcnow(),
        )
        self.repo.add(deployment)
        guard.active_deployment_id = deployment.deployment_id
        await self.repo.flush()
        deployment_key_id = deployment.deployment_id
        try:
            # Make the outbox durable before the provider is touched.
            await self.repo.commit()
        except Exception as exc:
            deployment.status = PolicyDeploymentState.FAILED.value
            deployment.error_code = "database_commit_failed"
            deployment.error_message = self._safe_deployment_error("database_commit_failed")
            await self._recover_deployment_state(
                deployment,
                PolicyDeploymentState.FAILED.value,
                error_code="database_commit_failed",
                error_message=self._safe_deployment_error("database_commit_failed"),
            )
            try:
                await self.repo.flush()
            except Exception:
                pass
            raise NetworkPolicyDeploymentError(
                "could not persist pending policy deployment",
                deployment_id=deployment_key_id,
            ) from exc
        return policy, current, deployment

    async def _provider_apply(
        self,
        deployment: NetworkPolicyDeploymentORM,
        *,
        publisher: Callable[[dict[str, Any]], Awaitable[Any]],
        readback: Callable[[], Awaitable[Any]] | None,
    ) -> dict[str, Any]:
        artifact = self._deployment_artifact(deployment.artifact_json)
        result = await publisher(artifact)
        observed: Any = result if isinstance(result, (Mapping, str)) else None
        if observed is None and readback is not None:
            observed = await readback()
        if observed is None:
            owner = getattr(publisher, "__self__", None)
            bound_reader = getattr(owner, "read_policy", None)
            if bound_reader is not None:
                observed = await bound_reader()
        observed_artifact = self._deployment_artifact(observed)
        if observed_artifact != artifact:
            raise NetworkPolicyDeploymentError(
                "provider policy readback does not match requested revision"
            )
        deployment.provider_revision = self._artifact_revision(observed_artifact)
        deployment.provider_artifact_json = _json_dump(observed_artifact)
        deployment.attempts += 1
        return observed_artifact

    async def _complete_policy_deployment(
        self,
        deployment_id: str,
        *,
        actor: str,
    ) -> NetworkPolicyResponse:
        deployment = await self.repo.deployment(deployment_id, for_update=True)
        if deployment is None:
            raise NetworkNotFoundError(f"Policy deployment {deployment_id} not found")
        policy = await self.repo.policy(deployment.policy_id, for_update=True)
        if policy is None:
            raise NetworkNotFoundError(f"Network policy {deployment.policy_id} not found")
        current = await self.repo.active_policy(for_update=True)
        self._require_expected_revision(current, deployment.expected_active_revision)
        if current and current.policy_id != policy.policy_id:
            current.state = (
                PolicyState.ROLLED_BACK.value
                if deployment.operation == "rollback"
                else PolicyState.SUPERSEDED.value
            )
            # The single-active partial index is enforced during each UPDATE
            # on SQLite/PostgreSQL; release the old active row before setting
            # the target active.
            await self.repo.flush()
        policy.state = PolicyState.ACTIVE.value
        policy.activated_at = _utcnow()
        await self.repo.flush()
        await self._audit(
            policy,
            "rollback" if deployment.operation == "rollback" else "activate",
            actor,
            {
                "previous_policy_id": current.policy_id if current else None,
                "deployment_id": deployment.deployment_id,
                "provider_revision": deployment.provider_revision,
            },
        )
        deployment.status = PolicyDeploymentState.COMPLETED.value
        deployment.completed_at = _utcnow()
        deployment.reconciled_at = _utcnow()
        deployment.updated_at = _utcnow()
        deployment.error_code = None
        deployment.error_message = None
        await self.repo.clear_policy_activation_lock(deployment.deployment_id)
        await self.repo.flush()
        try:
            await self.repo.commit()
        except Exception:
            # The provider_applied checkpoint is the durable recovery truth.
            # Keep the identity in that state when the final local commit is
            # rejected; callers can reconcile without guessing whether a PUT
            # happened.
            await self.repo.session.rollback()
            deployment.status = PolicyDeploymentState.PROVIDER_APPLIED.value
            deployment.completed_at = None
            deployment.reconciled_at = None
            deployment.updated_at = _utcnow()
            try:
                await self.repo.flush()
            except Exception:
                pass
            raise
        return self.policy_response(policy)

    async def activate_policy(
        self,
        policy_id: str,
        *,
        actor: str,
        expected_active_revision: str | None,
        publisher: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        readback: Callable[[], Awaitable[Any]] | None = None,
        provider: str = "local",
        publish_mode: str = "local",
        idempotency_key: str | None = None,
    ) -> NetworkPolicyResponse:
        if publisher is None:
            if publish_mode in {"file", "database"}:
                raise NetworkConflictError(
                    "a provider publisher is required for configured policy mode"
                )
            # Local/unit mode has no external side effect; keep it transactional
            # but serialize the first activation race.
            await self.repo.lock_policy_activation()
            policy = await self.repo.policy(policy_id, for_update=True)
            if policy is None:
                raise NetworkNotFoundError(f"Network policy {policy_id} not found")
            if policy.state not in {PolicyState.CANDIDATE.value, PolicyState.SUPERSEDED.value}:
                raise NetworkConflictError("Only candidate or superseded policy versions can be activated")
            current = await self.repo.active_policy(for_update=True)
            self._require_expected_revision(current, expected_active_revision)
            if current and current.policy_id != policy.policy_id:
                current.state = PolicyState.SUPERSEDED.value
                await self.repo.flush()
            policy.state = PolicyState.ACTIVE.value
            policy.activated_at = _utcnow()
            await self.repo.flush()
            await self._audit(
                policy,
                "activate",
                actor,
                {"previous_policy_id": current.policy_id if current else None},
            )
            return self.policy_response(policy)

        if publish_mode == "file":
            raise NetworkConflictError(
                "file policy mode is fail-closed; publish a reviewed artifact outside database mode"
            )
        _policy, _current, deployment = await self._prepare_policy_deployment(
            policy_id,
            operation="activate",
            actor=actor,
            expected_active_revision=expected_active_revision,
            provider=provider,
            idempotency_key=idempotency_key,
        )
        deployment_key_id = deployment.deployment_id
        if deployment.status == PolicyDeploymentState.COMPLETED.value:
            return self.policy_response(_policy)
        try:
            await self._provider_apply(deployment, publisher=publisher, readback=readback)
        except Exception as exc:
            error_code = (
                "provider_readback_mismatch"
                if isinstance(exc, NetworkPolicyDeploymentError)
                else "provider_publish_failed"
            )
            try:
                await self._persist_deployment_state(
                    deployment,
                    PolicyDeploymentState.RECONCILIATION_REQUIRED.value
                    if isinstance(exc, NetworkPolicyDeploymentError)
                    else PolicyDeploymentState.FAILED.value,
                    error_code=error_code,
                    error_message=self._safe_deployment_error(error_code),
                )
            except Exception:
                await self._recover_deployment_state(
                    deployment,
                    PolicyDeploymentState.RECONCILIATION_REQUIRED.value
                    if isinstance(exc, NetworkPolicyDeploymentError)
                    else PolicyDeploymentState.FAILED.value,
                    error_code=error_code,
                    error_message=self._safe_deployment_error(error_code),
                )
            if isinstance(exc, NetworkPolicyDeploymentError):
                raise
            raise NetworkPolicyDeploymentError(
                "provider policy publish failed", deployment_id=deployment_key_id
            ) from exc
        try:
            # Separate checkpoint commit makes provider success durable even if
            # the policy-state transaction below later fails.
            await self._persist_deployment_state(
                deployment,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                clear_guard=False,
            )
            return await self._complete_policy_deployment(
                deployment.deployment_id,
                actor=deployment.actor,
            )
        except Exception as exc:
            await self._recover_deployment_state(
                deployment,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                error_code="database_commit_failed",
                error_message=self._safe_deployment_error("database_commit_failed"),
                include_provider_observation=True,
                clear_guard=False,
            )
            raise NetworkPolicyDeploymentError(
                "provider policy applied but local activation is pending reconciliation",
                deployment_id=deployment_key_id,
            ) from exc

    async def rollback_policy(
        self,
        target_policy_id: str,
        *,
        actor: str,
        expected_active_revision: str | None,
        publisher: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        readback: Callable[[], Awaitable[Any]] | None = None,
        provider: str = "local",
        publish_mode: str = "local",
        idempotency_key: str | None = None,
    ) -> NetworkPolicyResponse:
        if publisher is None:
            if publish_mode in {"file", "database"}:
                raise NetworkConflictError(
                    "a provider publisher is required for configured policy mode"
                )
            await self.repo.lock_policy_activation()
            target = await self.repo.policy(target_policy_id, for_update=True)
            if target is None:
                raise NetworkNotFoundError(f"Network policy {target_policy_id} not found")
            if target.state not in {
                PolicyState.ACTIVE.value,
                PolicyState.SUPERSEDED.value,
                PolicyState.ROLLED_BACK.value,
            }:
                raise NetworkConflictError("Rollback target must have been active previously")
            current = await self.repo.active_policy(for_update=True)
            self._require_expected_revision(current, expected_active_revision)
            if current and current.policy_id == target.policy_id:
                return self.policy_response(target)
            if current:
                current.state = PolicyState.ROLLED_BACK.value
                await self.repo.flush()
            target.state = PolicyState.ACTIVE.value
            target.activated_at = _utcnow()
            await self.repo.flush()
            await self._audit(
                target,
                "rollback",
                actor,
                {"rolled_back_policy_id": current.policy_id if current else None},
            )
            return self.policy_response(target)

        if publish_mode == "file":
            raise NetworkConflictError(
                "file policy mode is fail-closed; publish a reviewed artifact outside database mode"
            )
        target, _current, deployment = await self._prepare_policy_deployment(
            target_policy_id,
            operation="rollback",
            actor=actor,
            expected_active_revision=expected_active_revision,
            provider=provider,
            idempotency_key=idempotency_key,
        )
        deployment_key_id = deployment.deployment_id
        if deployment.status == PolicyDeploymentState.COMPLETED.value:
            return self.policy_response(target)
        try:
            await self._provider_apply(deployment, publisher=publisher, readback=readback)
        except Exception as exc:
            error_code = (
                "provider_readback_mismatch"
                if isinstance(exc, NetworkPolicyDeploymentError)
                else "provider_publish_failed"
            )
            try:
                await self._persist_deployment_state(
                    deployment,
                    PolicyDeploymentState.RECONCILIATION_REQUIRED.value
                    if isinstance(exc, NetworkPolicyDeploymentError)
                    else PolicyDeploymentState.FAILED.value,
                    error_code=error_code,
                    error_message=self._safe_deployment_error(error_code),
                )
            except Exception:
                await self._recover_deployment_state(
                    deployment,
                    PolicyDeploymentState.RECONCILIATION_REQUIRED.value
                    if isinstance(exc, NetworkPolicyDeploymentError)
                    else PolicyDeploymentState.FAILED.value,
                    error_code=error_code,
                    error_message=self._safe_deployment_error(error_code),
                )
            if isinstance(exc, NetworkPolicyDeploymentError):
                raise
            raise NetworkPolicyDeploymentError(
                "provider policy rollback failed", deployment_id=deployment_key_id
            ) from exc
        try:
            await self._persist_deployment_state(
                deployment,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                clear_guard=False,
            )
            return await self._complete_policy_deployment(deployment.deployment_id, actor=actor)
        except Exception as exc:
            await self._recover_deployment_state(
                deployment,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                error_code="database_commit_failed",
                error_message=self._safe_deployment_error("database_commit_failed"),
                include_provider_observation=True,
                clear_guard=False,
            )
            raise NetworkPolicyDeploymentError(
                "provider rollback applied but local activation is pending reconciliation",
                deployment_id=deployment_key_id,
            ) from exc

    async def reconcile_policy_deployment(
        self,
        deployment_id: str,
        *,
        actor: str,
        publisher: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        readback: Callable[[], Awaitable[Any]] | None = None,
    ) -> NetworkPolicyDeploymentResponse:
        """Retry/finalize an outbox row after a provider or DB failure."""
        await self.repo.lock_policy_activation()
        deployment = await self.repo.deployment(deployment_id, for_update=True)
        if deployment is None:
            raise NetworkNotFoundError(f"Policy deployment {deployment_id} not found")
        if deployment.status == PolicyDeploymentState.COMPLETED.value:
            return self.deployment_response(deployment)
        if publisher is None:
            raise NetworkPolicyDeploymentError(
                "provider publisher is required for reconciliation",
                deployment_id=deployment_id,
            )
        try:
            if deployment.status == PolicyDeploymentState.PROVIDER_APPLIED.value:
                observed = await readback() if readback is not None else None
                if observed is None:
                    owner = getattr(publisher, "__self__", None)
                    bound_reader = getattr(owner, "read_policy", None)
                    if bound_reader is not None:
                        observed = await bound_reader()
                observed_artifact = self._deployment_artifact(observed)
                requested = self._deployment_artifact(deployment.artifact_json)
                if observed_artifact != requested:
                    raise NetworkPolicyDeploymentError(
                        "provider policy readback does not match requested revision"
                    )
                deployment.provider_revision = self._artifact_revision(observed_artifact)
                deployment.provider_artifact_json = _json_dump(observed_artifact)
            else:
                await self._provider_apply(deployment, publisher=publisher, readback=readback)
        except Exception as exc:
            error_code = (
                "provider_readback_mismatch"
                if isinstance(exc, NetworkPolicyDeploymentError)
                else "provider_reconcile_failed"
            )
            try:
                await self._persist_deployment_state(
                    deployment,
                    PolicyDeploymentState.RECONCILIATION_REQUIRED.value,
                    error_code=error_code,
                    error_message=self._safe_deployment_error(error_code),
                )
            except Exception:
                await self._recover_deployment_state(
                    deployment,
                    PolicyDeploymentState.RECONCILIATION_REQUIRED.value,
                    error_code=error_code,
                    error_message=self._safe_deployment_error(error_code),
                )
            if isinstance(exc, NetworkPolicyDeploymentError):
                raise
            raise NetworkPolicyDeploymentError(
                "provider reconciliation failed", deployment_id=deployment_id
            ) from exc
        try:
            await self._persist_deployment_state(
                deployment,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                clear_guard=False,
            )
            await self._complete_policy_deployment(deployment_id, actor=actor)
        except Exception as exc:
            await self._recover_deployment_state(
                deployment,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                error_code="database_commit_failed",
                error_message=self._safe_deployment_error("database_commit_failed"),
                include_provider_observation=True,
                clear_guard=False,
            )
            raise NetworkPolicyDeploymentError(
                "provider is consistent but local policy reconciliation is pending",
                deployment_id=deployment_id,
            ) from exc
        refreshed = await self.repo.deployment(deployment_id)
        if refreshed is None:
            raise NetworkNotFoundError(f"Policy deployment {deployment_id} not found")
        return self.deployment_response(refreshed)

    async def get_policy_deployment(self, deployment_id: str) -> NetworkPolicyDeploymentResponse:
        deployment = await self.repo.deployment(deployment_id)
        if deployment is None:
            raise NetworkNotFoundError(f"Policy deployment {deployment_id} not found")
        return self.deployment_response(deployment)

    async def list_policy_deployments(
        self,
        *,
        status: str | None = None,
        policy_id: str | None = None,
        limit: int = 100,
    ) -> list[NetworkPolicyDeploymentResponse]:
        return [
            self.deployment_response(item)
            for item in await self.repo.deployments(status=status, policy_id=policy_id, limit=limit)
        ]

    async def reconcile_pending_policy_deployments(
        self,
        *,
        actor: str,
        publisher: Callable[[dict[str, Any]], Awaitable[Any]],
        readback: Callable[[], Awaitable[Any]] | None = None,
        limit: int = 20,
    ) -> list[NetworkPolicyDeploymentResponse]:
        """Reconcile a bounded batch for a worker/maintenance command."""
        rows = await self.repo.deployments(limit=max(1, min(limit, 1000)))
        results: list[NetworkPolicyDeploymentResponse] = []
        for row in rows:
            if row.status not in {
                PolicyDeploymentState.PENDING.value,
                PolicyDeploymentState.PROVIDER_APPLIED.value,
                PolicyDeploymentState.RECONCILIATION_REQUIRED.value,
                PolicyDeploymentState.FAILED.value,
            }:
                continue
            try:
                results.append(
                    await self.reconcile_policy_deployment(
                        row.deployment_id,
                        actor=actor,
                        publisher=publisher,
                        readback=readback,
                    )
                )
            except (NetworkPolicyDeploymentError, NetworkConflictError):
                # The individual row retains its failure/reconciliation state;
                # one bad provider operation must not abort the whole batch.
                refreshed = await self.repo.deployment(row.deployment_id)
                if refreshed is not None:
                    results.append(self.deployment_response(refreshed))
        return results

    async def list_policies(self, limit: int = 100) -> list[NetworkPolicyResponse]:
        return [self.policy_response(item) for item in await self.repo.policies(limit)]

    async def _audit(
        self, policy: NetworkPolicyORM, action: str, actor: str, detail: dict[str, Any]
    ) -> None:
        await self.repo.audit(
            NetworkPolicyAuditORM(
                audit_id=_public_id("npa"),
                policy_id=policy.policy_id,
                action=action,
                actor=actor,
                detail_json=_json_dump(detail),
            )
        )

    @staticmethod
    def policy_response(item: NetworkPolicyORM) -> NetworkPolicyResponse:
        return NetworkPolicyResponse(
            policy_id=item.policy_id,
            name=item.name,
            version=item.version,
            state=item.state,
            revision=item.revision,
            source=_json_load(item.source_json, {}),
            compiled=_json_load(item.compiled_json, {}),
            created_by=item.created_by,
            created_at=item.created_at,
            activated_at=item.activated_at,
            notes=item.notes,
        )

    @staticmethod
    def deployment_response(item: NetworkPolicyDeploymentORM) -> NetworkPolicyDeploymentResponse:
        return NetworkPolicyDeploymentResponse(
            deployment_id=item.deployment_id,
            policy_id=item.policy_id,
            operation=item.operation,
            provider=item.provider,
            policy_revision=item.policy_revision,
            expected_active_revision=item.expected_active_revision,
            status=item.status,
            actor=item.actor,
            provider_revision=item.provider_revision,
            error_code=item.error_code,
            error_message=item.error_message,
            attempts=item.attempts,
            created_at=item.created_at,
            updated_at=item.updated_at,
            provider_applied_at=item.provider_applied_at,
            completed_at=item.completed_at,
            reconciled_at=item.reconciled_at,
        )
