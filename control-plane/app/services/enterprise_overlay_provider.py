"""Strict HTTP adapters for Tailscale Enterprise and NetBird.

The adapters implement only operations whose provider API has an authoritative
read-back.  They do not translate NetBird policy resources into a Tailscale
policy file, and they expose NetBird route changes as resource toggles rather
than route approvals.
"""
from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import re
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

import httpx

from app.core.enterprise_overlay_config import NetBirdSettings, TailscaleEnterpriseSettings
from app.services.overlay_provider import (
    NETBIRD_CAPABILITIES,
    TAILSCALE_ENTERPRISE_CAPABILITIES,
    OverlayCapability,
    OverlayCapabilityError,
    OverlayProviderCapabilities,
    OverlayRouteState,
)
from app.services.overlay_service import (
    CreatedNodeEnrollment,
    CreatedPreAuthKey,
    OverlayAuthenticationError,
    OverlayHealth,
    OverlayNotFoundError,
    OverlayNode,
    OverlayResponseError,
    OverlayTimeoutError,
    OverlayUnavailableError,
    OverlayUpstreamError,
)


_RESOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TAILSCALE_TAG_RE = re.compile(r"^tag:[A-Za-z][A-Za-z0-9-]{0,62}$")


def _resource_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _RESOURCE_ID_RE.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def _optional_string(value: Any, *, max_length: int = 512) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise OverlayResponseError
    text = str(value).strip()
    if not text:
        return None
    if len(text) > max_length:
        raise OverlayResponseError
    return text


def _required_string(value: Any, *, max_length: int = 512) -> str:
    result = _optional_string(value, max_length=max_length)
    if result is None:
        raise OverlayResponseError
    return result


def _string_list(
    value: Any,
    *,
    max_items: int,
    max_length: int,
) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > max_items:
        raise OverlayResponseError
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > max_length:
            raise OverlayResponseError
        if item not in result:
            result.append(item)
    return result


def _ip_addresses(*values: Any) -> list[str]:
    result: list[str] = []
    for value in values:
        if value is None or value == "":
            continue
        candidates = value if isinstance(value, list) else [value]
        if len(candidates) > 8:
            raise OverlayResponseError
        for candidate in candidates:
            if not isinstance(candidate, str):
                raise OverlayResponseError
            try:
                normalized = str(ipaddress.ip_address(candidate))
            except ValueError:
                raise OverlayResponseError from None
            if normalized not in result:
                result.append(normalized)
    return result


def _canonical_prefix(value: str) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("invalid subnet route")
    try:
        return str(ipaddress.ip_network(value, strict=True))
    except ValueError:
        raise ValueError("invalid subnet route") from None


def _route_list(value: Any) -> list[str]:
    raw = _string_list(value, max_items=256, max_length=64)
    try:
        return list(dict.fromkeys(str(ipaddress.ip_network(item, strict=True)) for item in raw))
    except ValueError:
        raise OverlayResponseError from None


def _json_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("policy must be a JSON object")
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        decoded = json.loads(encoded)
    except (TypeError, ValueError, UnicodeError):
        raise ValueError("policy must be a JSON object") from None
    if not isinstance(decoded, dict) or len(encoded.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("policy must be a bounded JSON object")
    return decoded


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise OverlayResponseError from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class _EnterpriseHTTPClient:
    MAX_RESPONSE_BYTES = 10 * 1024 * 1024

    def __init__(
        self,
        *,
        base_url: str,
        authorization: str,
        timeout_seconds: float,
        verify_tls: bool,
        transport: httpx.AsyncBaseTransport | None,
        provider: str,
    ) -> None:
        self._base_url = base_url
        self._authorization = authorization
        self._timeout_seconds = timeout_seconds
        self._verify_tls = verify_tls
        self._transport = transport
        self._provider = provider

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        request_headers = {
            "Accept": "application/json",
            "Authorization": self._authorization,
            "User-Agent": "vpsaggregation-control-plane/provider-conformance-v1",
        }
        if headers:
            request_headers.update(headers)
        try:
            async with httpx.AsyncClient(
                base_url=f"{self._base_url.rstrip('/')}/",
                headers=request_headers,
                timeout=httpx.Timeout(self._timeout_seconds),
                verify=self._verify_tls,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                request = client.build_request(
                    method, path.lstrip("/"), json=json_body
                )
                streamed = await client.send(request, stream=True)
                declared_length = streamed.headers.get("content-length")
                if declared_length is not None:
                    try:
                        parsed_length = int(declared_length)
                        if parsed_length < 0 or parsed_length > self.MAX_RESPONSE_BYTES:
                            await streamed.aclose()
                            raise OverlayResponseError
                    except ValueError:
                        await streamed.aclose()
                        raise OverlayResponseError from None
                content = bytearray()
                async for chunk in streamed.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > self.MAX_RESPONSE_BYTES:
                        await streamed.aclose()
                        raise OverlayResponseError
                await streamed.aclose()
                response = httpx.Response(
                    status_code=streamed.status_code,
                    headers=streamed.headers,
                    content=bytes(content),
                    request=request,
                )
        except httpx.TimeoutException:
            raise OverlayTimeoutError from None
        except httpx.RequestError:
            raise OverlayUnavailableError from None

        if response.status_code in {401, 403}:
            raise OverlayAuthenticationError
        if response.status_code == 404:
            raise OverlayNotFoundError
        if response.status_code >= 400 or response.is_redirect:
            raise OverlayUpstreamError
        return response

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            raise OverlayResponseError from None
        if not isinstance(payload, dict):
            raise OverlayResponseError
        return payload

    @staticmethod
    def _json_array(response: httpx.Response, *, max_items: int = 10_000) -> list[Any]:
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            raise OverlayResponseError from None
        if not isinstance(payload, list) or len(payload) > max_items:
            raise OverlayResponseError
        return payload


class TailscaleEnterpriseProvider(_EnterpriseHTTPClient):
    """Adapter for the stable Tailscale v2 API using scoped bearer tokens."""

    name = "tailscale_enterprise"
    capabilities: OverlayProviderCapabilities = TAILSCALE_ENTERPRISE_CAPABILITIES

    def __init__(
        self,
        config: TailscaleEnterpriseSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self._now = now or (lambda: datetime.now(timezone.utc))
        super().__init__(
            base_url=config.api_url,
            authorization=f"Bearer {config.access_token.get_secret_value()}",
            timeout_seconds=config.timeout_seconds,
            verify_tls=config.verify_tls,
            transport=transport,
            provider=self.name,
        )

    @property
    def _tailnet_path(self) -> str:
        return quote(self.config.tailnet, safe="")

    @staticmethod
    def _node(payload: Mapping[str, Any]) -> OverlayNode:
        node_id = _optional_string(payload.get("nodeId")) or _required_string(payload.get("id"))
        name = _optional_string(payload.get("hostname"), max_length=255)
        dns_name = _optional_string(payload.get("name"), max_length=255)
        name = name or dns_name
        if name is None:
            raise OverlayResponseError
        tags = _string_list(payload.get("tags"), max_items=32, max_length=68)
        if any(not _TAILSCALE_TAG_RE.fullmatch(tag) for tag in tags):
            raise OverlayResponseError
        enabled_routes = _route_list(payload.get("enabledRoutes"))
        advertised_routes = _route_list(payload.get("advertisedRoutes"))
        return OverlayNode(
            id=node_id,
            name=name,
            given_name=dns_name,
            user_id=None,
            user=_optional_string(payload.get("user"), max_length=320),
            ip_addresses=_ip_addresses(payload.get("addresses")),
            online=payload.get("connectedToControl") is True,
            last_seen=_optional_string(payload.get("lastSeen")),
            expiry=_optional_string(payload.get("expires")),
            created_at=_optional_string(payload.get("created")),
            tags=tags,
            approved_routes=enabled_routes,
            available_routes=advertised_routes,
            subnet_routes=advertised_routes,
        )

    async def health(self) -> OverlayHealth:
        await self.list_nodes()
        return OverlayHealth(provider=self.name, status="healthy")

    async def list_nodes(self) -> list[OverlayNode]:
        response = await self._request("GET", f"tailnet/{self._tailnet_path}/devices")
        payload = self._json_object(response)
        raw_devices = payload.get("devices")
        if not isinstance(raw_devices, list) or len(raw_devices) > 10_000:
            raise OverlayResponseError
        nodes: list[OverlayNode] = []
        for item in raw_devices:
            if not isinstance(item, dict):
                raise OverlayResponseError
            nodes.append(self._node(item))
        return nodes

    async def _get_node(self, node_id: str) -> OverlayNode:
        node_id = _resource_id(node_id, "Tailscale device ID")
        response = await self._request("GET", f"device/{quote(node_id, safe='')}")
        return self._node(self._json_object(response))

    async def expire_node(self, node_id: str) -> None:
        self.capabilities.require(self.name, OverlayCapability.NODE_EXPIRE)
        node_id = _resource_id(node_id, "Tailscale device ID")
        try:
            await self._request("POST", f"device/{quote(node_id, safe='')}/expire")
        except OverlayNotFoundError:
            if await self.node_is_revoked(node_id):
                return
            raise
        if not await self.node_is_revoked(node_id):
            raise OverlayUpstreamError

    async def revoke_node(self, node_id: str) -> None:
        # Revocation uses key expiry, preserving the device record for audit.
        await self.expire_node(node_id)

    async def node_is_revoked(self, node_id: str) -> bool:
        self.capabilities.require(self.name, OverlayCapability.NODE_REVOKE)
        try:
            observed = await self._get_node(node_id)
        except OverlayNotFoundError:
            return True
        if not observed.expiry:
            return False
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return _parse_time(observed.expiry) <= now.astimezone(timezone.utc)

    async def set_node_tags(self, node_id: str, tags: Sequence[str]) -> None:
        self.capabilities.require(self.name, OverlayCapability.NODE_TAGS)
        node_id = _resource_id(node_id, "Tailscale device ID")
        normalized = list(dict.fromkeys(tags))
        if len(normalized) > 32 or any(
            not isinstance(tag, str) or not _TAILSCALE_TAG_RE.fullmatch(tag)
            for tag in normalized
        ):
            raise ValueError("invalid Tailscale tags")
        await self._request(
            "POST",
            f"device/{quote(node_id, safe='')}/tags",
            json_body={"tags": normalized},
        )
        if set((await self._get_node(node_id)).tags) != set(normalized):
            raise OverlayUpstreamError

    @staticmethod
    def _route_state(payload: Mapping[str, Any]) -> OverlayRouteState:
        return OverlayRouteState(
            available_routes=tuple(_route_list(payload.get("advertisedRoutes"))),
            enabled_routes=tuple(_route_list(payload.get("enabledRoutes"))),
        )

    async def read_route_state(self, node_id: str) -> OverlayRouteState:
        self.capabilities.require(self.name, OverlayCapability.ROUTE_READBACK)
        node_id = _resource_id(node_id, "Tailscale device ID")
        response = await self._request("GET", f"device/{quote(node_id, safe='')}/routes")
        return self._route_state(self._json_object(response))

    async def set_route_approval(
        self, node_id: str, prefix: str, *, enabled: bool
    ) -> list[str]:
        self.capabilities.require(self.name, OverlayCapability.ROUTE_APPROVAL)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        node_id = _resource_id(node_id, "Tailscale device ID")
        canonical = _canonical_prefix(prefix)
        current = await self.read_route_state(node_id)
        desired = set(current.enabled_routes)
        if enabled:
            if canonical not in set(current.available_routes) and canonical not in desired:
                raise OverlayUpstreamError
            desired.add(canonical)
        else:
            desired.discard(canonical)
        expected = tuple(sorted(desired))
        response = await self._request(
            "POST",
            f"device/{quote(node_id, safe='')}/routes",
            json_body={"routes": list(expected)},
        )
        mutation_state = self._route_state(self._json_object(response))
        if set(mutation_state.enabled_routes) != set(expected):
            raise OverlayUpstreamError
        observed = await self.read_route_state(node_id)
        if set(observed.enabled_routes) != set(expected):
            raise OverlayUpstreamError
        return list(observed.enabled_routes)

    async def validate_policy(self, policy: Mapping[str, Any]) -> None:
        self.capabilities.require(self.name, OverlayCapability.POLICY_VALIDATE)
        normalized = _json_mapping(policy)
        if "grants" in normalized and not isinstance(normalized["grants"], list):
            raise ValueError("Tailscale grants must be a JSON array")
        await self._request(
            "POST",
            f"tailnet/{self._tailnet_path}/acl/validate",
            json_body=normalized,
        )

    async def _read_policy_response(self) -> tuple[dict[str, Any], str | None]:
        response = await self._request(
            "GET",
            f"tailnet/{self._tailnet_path}/acl",
            headers={"Accept": "application/json"},
        )
        return self._json_object(response), response.headers.get("etag")

    async def read_policy(self) -> Mapping[str, Any]:
        self.capabilities.require(self.name, OverlayCapability.POLICY_READBACK)
        policy, _etag = await self._read_policy_response()
        return policy

    async def publish_policy(self, policy: Mapping[str, Any]) -> Mapping[str, Any]:
        capability = (
            OverlayCapability.GRANTS_PUBLISH
            if isinstance(policy, Mapping) and "grants" in policy
            else OverlayCapability.POLICY_PUBLISH
        )
        self.capabilities.require(self.name, capability)
        expected = _json_mapping(policy)
        await self.validate_policy(expected)
        _current, etag = await self._read_policy_response()
        if (
            not etag
            or len(etag) > 256
            or any(character in etag for character in ("\r", "\n"))
        ):
            raise OverlayResponseError
        response = await self._request(
            "POST",
            f"tailnet/{self._tailnet_path}/acl",
            json_body=expected,
            headers={"Accept": "application/json", "If-Match": etag},
        )
        if self._json_object(response) != expected:
            raise OverlayUpstreamError
        observed = await self.read_policy()
        if observed != expected:
            raise OverlayUpstreamError
        return observed

    async def create_preauth_key(
        self,
        *,
        user_id: int,
        expiration_seconds: int,
        reusable: bool = False,
        ephemeral: bool = False,
        acl_tags: Sequence[str] = (),
    ) -> CreatedPreAuthKey:
        self.capabilities.require(self.name, OverlayCapability.ENROLLMENT_CREATE)
        if user_id != 0:
            raise ValueError("Tailscale auth keys cannot target a local numeric user ID")
        if not 300 <= expiration_seconds <= 30 * 24 * 60 * 60:
            raise ValueError("expiration_seconds is outside the supported range")
        requested_tags = tuple(acl_tags) if acl_tags else self.config.enrollment_tags
        if requested_tags != self.config.enrollment_tags:
            raise ValueError("auth-key tags must match the configured OAuth credential tags")
        response = await self._request(
            "POST",
            f"tailnet/{self._tailnet_path}/keys",
            json_body={
                "keyType": "auth",
                "expirySeconds": expiration_seconds,
                "capabilities": {
                    "devices": {
                        "create": {
                            "reusable": reusable,
                            "ephemeral": ephemeral,
                            "preauthorized": True,
                            "tags": list(requested_tags),
                        }
                    }
                },
            },
        )
        payload = self._json_object(response)
        key_id = _required_string(payload.get("id"), max_length=128)
        key = _required_string(payload.get("key"), max_length=4096)
        expiration = _required_string(payload.get("expires"), max_length=64)
        _parse_time(expiration)
        return CreatedPreAuthKey(
            provider=self.name,
            id=key_id,
            key=key,
            user_id=0,
            reusable=reusable,
            ephemeral=ephemeral,
            expiration=expiration,
            acl_tags=list(requested_tags),
        )

    async def create_node_enrollment(self) -> CreatedNodeEnrollment:
        key = await self.create_preauth_key(
            user_id=0,
            expiration_seconds=self.config.enrollment_expiration_seconds,
            acl_tags=self.config.enrollment_tags,
        )
        return CreatedNodeEnrollment(
            provider=self.name,
            login_server=self.config.login_url,
            auth_key=key.key,
            expiration=key.expiration,
            provider_key_id=key.id or "",
        )

    async def enrollment_is_revoked(self, key_id: str) -> bool:
        self.capabilities.require(self.name, OverlayCapability.ENROLLMENT_REVOKE)
        key_id = _resource_id(key_id, "Tailscale key ID")
        try:
            response = await self._request(
                "GET", f"tailnet/{self._tailnet_path}/keys/{quote(key_id, safe='')}"
            )
        except OverlayNotFoundError:
            return True
        payload = self._json_object(response)
        invalid = payload.get("invalid", False)
        if not isinstance(invalid, bool):
            raise OverlayResponseError
        return invalid

    async def revoke_enrollment(self, key_id: str) -> None:
        self.capabilities.require(self.name, OverlayCapability.ENROLLMENT_REVOKE)
        key_id = _resource_id(key_id, "Tailscale key ID")
        try:
            await self._request(
                "DELETE", f"tailnet/{self._tailnet_path}/keys/{quote(key_id, safe='')}"
            )
        except OverlayNotFoundError:
            pass
        if not await self.enrollment_is_revoked(key_id):
            raise OverlayUpstreamError


class NetBirdProvider(_EnterpriseHTTPClient):
    """Adapter for NetBird's Management API and its resource-based semantics."""

    name = "netbird"
    capabilities: OverlayProviderCapabilities = NETBIRD_CAPABILITIES

    _ROUTE_FIELDS = (
        "description",
        "network_id",
        "enabled",
        "peer",
        "peer_groups",
        "network",
        "domains",
        "metric",
        "masquerade",
        "groups",
        "keep_route",
        "access_control_groups",
        "skip_auto_apply",
    )

    def __init__(
        self,
        config: NetBirdSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        auth_prefix = "Token" if config.auth_scheme == "token" else "Bearer"
        super().__init__(
            base_url=config.api_url,
            authorization=f"{auth_prefix} {config.access_token.get_secret_value()}",
            timeout_seconds=config.timeout_seconds,
            verify_tls=config.verify_tls,
            transport=transport,
            provider=self.name,
        )

    @staticmethod
    def _node(payload: Mapping[str, Any]) -> OverlayNode:
        node_id = _required_string(payload.get("id"), max_length=128)
        name = _required_string(payload.get("name"), max_length=255)
        return OverlayNode(
            id=node_id,
            name=name,
            given_name=_optional_string(payload.get("dns_label"), max_length=255),
            user_id=_optional_string(payload.get("user_id"), max_length=512),
            user=None,
            ip_addresses=_ip_addresses(payload.get("ip"), payload.get("ipv6")),
            online=payload.get("connected") is True,
            last_seen=_optional_string(payload.get("last_seen")),
            expiry=None,
            created_at=_optional_string(payload.get("created_at")),
            # NetBird groups are not Tailscale/Headscale identity tags.
            tags=[],
        )

    async def health(self) -> OverlayHealth:
        await self.list_nodes()
        return OverlayHealth(provider=self.name, status="healthy")

    async def list_nodes(self) -> list[OverlayNode]:
        response = await self._request("GET", "peers")
        nodes: list[OverlayNode] = []
        for item in self._json_array(response):
            if not isinstance(item, dict):
                raise OverlayResponseError
            nodes.append(self._node(item))
        return nodes

    async def expire_node(self, node_id: str) -> None:
        raise OverlayCapabilityError(self.name, OverlayCapability.NODE_EXPIRE)

    async def revoke_node(self, node_id: str) -> None:
        self.capabilities.require(self.name, OverlayCapability.NODE_REVOKE)
        node_id = _resource_id(node_id, "NetBird peer ID")
        try:
            await self._request("DELETE", f"peers/{quote(node_id, safe='')}")
        except OverlayNotFoundError:
            pass
        if not await self.node_is_revoked(node_id):
            raise OverlayUpstreamError

    async def node_is_revoked(self, node_id: str) -> bool:
        self.capabilities.require(self.name, OverlayCapability.NODE_REVOKE)
        node_id = _resource_id(node_id, "NetBird peer ID")
        try:
            await self._request("GET", f"peers/{quote(node_id, safe='')}")
        except OverlayNotFoundError:
            return True
        return False

    async def set_node_tags(self, node_id: str, tags: Sequence[str]) -> None:
        raise OverlayCapabilityError(self.name, OverlayCapability.NODE_TAGS)

    async def _routes(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "routes")
        result: list[dict[str, Any]] = []
        for item in self._json_array(response):
            if not isinstance(item, dict):
                raise OverlayResponseError
            _required_string(item.get("id"), max_length=128)
            result.append(item)
        return result

    @staticmethod
    def _matching_routes(
        routes: Sequence[Mapping[str, Any]], node_id: str, prefix: str | None = None
    ) -> list[Mapping[str, Any]]:
        matches: list[Mapping[str, Any]] = []
        for route in routes:
            if route.get("peer") != node_id or route.get("peer_groups") not in (None, []):
                continue
            raw_network = route.get("network")
            if not isinstance(raw_network, str):
                continue
            try:
                network = str(ipaddress.ip_network(raw_network, strict=True))
            except ValueError:
                raise OverlayResponseError from None
            if prefix is None or network == prefix:
                matches.append(route)
        return matches

    async def read_route_state(self, node_id: str) -> OverlayRouteState:
        self.capabilities.require(self.name, OverlayCapability.ROUTE_READBACK)
        node_id = _resource_id(node_id, "NetBird peer ID")
        available: list[str] = []
        enabled: list[str] = []
        for route in self._matching_routes(await self._routes(), node_id):
            network = _canonical_prefix(_required_string(route.get("network"), max_length=64))
            if network not in available:
                available.append(network)
            route_enabled = route.get("enabled")
            if not isinstance(route_enabled, bool):
                raise OverlayResponseError
            if route_enabled and network not in enabled:
                enabled.append(network)
        return OverlayRouteState(tuple(sorted(available)), tuple(sorted(enabled)))

    @classmethod
    def _route_update_payload(cls, route: Mapping[str, Any], enabled: bool) -> dict[str, Any]:
        required = {
            "description": str,
            "network_id": str,
            "peer": str,
            "network": str,
            "metric": int,
            "masquerade": bool,
            "groups": list,
            "keep_route": bool,
        }
        for field, expected_type in required.items():
            value = route.get(field)
            if not isinstance(value, expected_type) or (
                expected_type is int and isinstance(value, bool)
            ):
                raise OverlayResponseError
        payload = {field: route[field] for field in cls._ROUTE_FIELDS if field in route}
        if payload.get("peer"):
            payload.pop("peer_groups", None)
        if payload.get("network"):
            payload.pop("domains", None)
        payload["enabled"] = enabled
        return payload

    async def set_route_approval(
        self, node_id: str, prefix: str, *, enabled: bool
    ) -> list[str]:
        # This compatibility method controls an existing route resource. The
        # capability matrix intentionally does not call it an approval.
        self.capabilities.require(self.name, OverlayCapability.ROUTE_RESOURCE_TOGGLE)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        node_id = _resource_id(node_id, "NetBird peer ID")
        canonical = _canonical_prefix(prefix)
        matches = self._matching_routes(await self._routes(), node_id, canonical)
        if not matches:
            raise OverlayNotFoundError
        if len(matches) != 1:
            raise OverlayResponseError
        route = matches[0]
        route_id = _resource_id(_required_string(route.get("id")), "NetBird route ID")
        response = await self._request(
            "PUT",
            f"routes/{quote(route_id, safe='')}",
            json_body=self._route_update_payload(route, enabled),
        )
        updated = self._json_object(response)
        if (
            _required_string(updated.get("id"), max_length=128) != route_id
            or updated.get("enabled") is not enabled
        ):
            raise OverlayUpstreamError
        readback = self._json_object(
            await self._request("GET", f"routes/{quote(route_id, safe='')}")
        )
        if (
            _required_string(readback.get("id"), max_length=128) != route_id
            or readback.get("peer") != node_id
            or readback.get("enabled") is not enabled
            or _canonical_prefix(_required_string(readback.get("network"), max_length=64))
            != canonical
        ):
            raise OverlayUpstreamError
        return list((await self.read_route_state(node_id)).enabled_routes)

    async def validate_policy(self, policy: Mapping[str, Any]) -> None:
        capability = (
            OverlayCapability.GRANTS_PUBLISH
            if isinstance(policy, Mapping) and "grants" in policy
            else OverlayCapability.POLICY_VALIDATE
        )
        raise OverlayCapabilityError(self.name, capability)

    async def read_policy(self) -> Mapping[str, Any]:
        self.capabilities.require(self.name, OverlayCapability.POLICY_READBACK)
        response = await self._request("GET", "policies")
        policies = self._json_array(response)
        normalized: list[dict[str, Any]] = []
        for item in policies:
            if not isinstance(item, dict):
                raise OverlayResponseError
            _required_string(item.get("id"), max_length=128)
            _required_string(item.get("name"), max_length=255)
            normalized.append(_json_mapping(item))
        return {"policies": normalized}

    async def publish_policy(self, policy: Mapping[str, Any]) -> Mapping[str, Any]:
        capability = (
            OverlayCapability.GRANTS_PUBLISH
            if isinstance(policy, Mapping) and "grants" in policy
            else OverlayCapability.POLICY_PUBLISH
        )
        raise OverlayCapabilityError(self.name, capability)

    async def create_preauth_key(
        self,
        *,
        user_id: int,
        expiration_seconds: int,
        reusable: bool = False,
        ephemeral: bool = False,
        acl_tags: Sequence[str] = (),
    ) -> CreatedPreAuthKey:
        self.capabilities.require(self.name, OverlayCapability.ENROLLMENT_CREATE)
        if user_id != 0:
            raise ValueError("NetBird setup keys cannot target a local numeric user ID")
        if acl_tags:
            raise ValueError("NetBird groups are not overlay identity tags")
        if not 86400 <= expiration_seconds <= 365 * 24 * 60 * 60:
            raise ValueError("expiration_seconds is outside NetBird's supported range")
        response = await self._request(
            "POST",
            "setup-keys",
            json_body={
                "name": self.config.enrollment_key_name,
                "type": "reusable" if reusable else "one-off",
                "expires_in": expiration_seconds,
                "auto_groups": list(self.config.enrollment_group_ids),
                "usage_limit": 0 if reusable else 1,
                "ephemeral": ephemeral,
            },
        )
        payload = self._json_object(response)
        key_id = _required_string(payload.get("id"), max_length=128)
        key = _required_string(payload.get("key"), max_length=4096)
        expiration = _required_string(payload.get("expires"), max_length=64)
        _parse_time(expiration)
        return CreatedPreAuthKey(
            provider=self.name,
            id=key_id,
            key=key,
            user_id=0,
            reusable=reusable,
            ephemeral=ephemeral,
            expiration=expiration,
            acl_tags=[],
        )

    async def create_node_enrollment(self) -> CreatedNodeEnrollment:
        key = await self.create_preauth_key(
            user_id=0,
            expiration_seconds=self.config.enrollment_expiration_seconds,
        )
        return CreatedNodeEnrollment(
            provider=self.name,
            login_server=self.config.management_url,
            auth_key=key.key,
            expiration=key.expiration,
            provider_key_id=key.id or "",
        )

    async def _setup_key(self, key_id: str) -> dict[str, Any]:
        key_id = _resource_id(key_id, "NetBird setup key ID")
        response = await self._request("GET", f"setup-keys/{quote(key_id, safe='')}")
        payload = self._json_object(response)
        if _required_string(payload.get("id"), max_length=128) != key_id:
            raise OverlayResponseError
        revoked = payload.get("revoked")
        if not isinstance(revoked, bool):
            raise OverlayResponseError
        _string_list(payload.get("auto_groups"), max_items=64, max_length=128)
        return payload

    async def enrollment_is_revoked(self, key_id: str) -> bool:
        self.capabilities.require(self.name, OverlayCapability.ENROLLMENT_REVOKE)
        try:
            payload = await self._setup_key(key_id)
        except OverlayNotFoundError:
            return True
        return payload["revoked"] is True

    async def revoke_enrollment(self, key_id: str) -> None:
        self.capabilities.require(self.name, OverlayCapability.ENROLLMENT_REVOKE)
        key_id = _resource_id(key_id, "NetBird setup key ID")
        try:
            current = await self._setup_key(key_id)
        except OverlayNotFoundError:
            return
        if current["revoked"] is not True:
            groups = _string_list(current.get("auto_groups"), max_items=64, max_length=128)
            response = await self._request(
                "PUT",
                f"setup-keys/{quote(key_id, safe='')}",
                json_body={"revoked": True, "auto_groups": groups},
            )
            updated = self._json_object(response)
            if updated.get("revoked") is not True:
                raise OverlayUpstreamError
        if not await self.enrollment_is_revoked(key_id):
            raise OverlayUpstreamError
