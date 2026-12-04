"""Safe, narrow client for the Headscale management API."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json as json_module
import math
import re
import ssl
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit

import httpx

from app.core.overlay_config import OverlaySettings, overlay_settings


class OverlayServiceError(Exception):
    """Base class for errors that routes may safely map to fixed messages."""


class OverlayDisabledError(OverlayServiceError):
    pass


class OverlayConfigurationError(OverlayServiceError):
    pass


class OverlayTimeoutError(OverlayServiceError):
    pass


class OverlayUnavailableError(OverlayServiceError):
    pass


class OverlayAuthenticationError(OverlayServiceError):
    pass


class OverlayUpstreamError(OverlayServiceError):
    pass


class OverlayNotFoundError(OverlayServiceError):
    pass


class OverlayResponseError(OverlayServiceError):
    pass


class OverlayMutationOutcomeUnknownError(OverlayServiceError):
    def __init__(
        self,
        *,
        candidate_ids: Sequence[str] = (),
        cleanup_confirmed: bool = False,
    ) -> None:
        self.candidate_ids = tuple(candidate_ids)
        self.cleanup_confirmed = cleanup_confirmed
        super().__init__("Overlay mutation outcome is unknown")


class _InvalidPolicyDocument(ValueError):
    """Internal marker for policy input that is not bounded HuJSON."""


def _normalize_hujson(raw: str) -> str:
    """Convert HuJSON/JWCC comments and trailing commas to strict JSON.

    HuJSON deliberately adds only C-style comments and trailing commas to
    JSON.  This scanner preserves strings character-for-character and replaces
    syntax it removes with whitespace, so it cannot introduce or join tokens.
    """
    output: list[str] = []
    index = 0
    in_string = False

    while index < len(raw):
        current = raw[index]
        if in_string:
            output.append(current)
            if current == "\\":
                index += 1
                if index < len(raw):
                    output.append(raw[index])
            elif current == '"':
                in_string = False
            index += 1
            continue

        if current == '"':
            in_string = True
            output.append(current)
            index += 1
            continue

        following = raw[index + 1] if index + 1 < len(raw) else ""
        if current == "/" and following == "/":
            output.extend((" ", " "))
            index += 2
            while index < len(raw) and raw[index] not in "\r\n":
                output.append(" ")
                index += 1
            continue

        if current == "/" and following == "*":
            output.extend((" ", " "))
            index += 2
            while index < len(raw):
                if index + 1 < len(raw) and raw[index : index + 2] == "*/":
                    output.extend((" ", " "))
                    index += 2
                    break
                output.append(raw[index] if raw[index] in "\r\n" else " ")
                index += 1
            else:
                raise _InvalidPolicyDocument("unterminated block comment")
            continue

        if current in "}]":
            previous = len(output) - 1
            while previous >= 0 and output[previous] in " \t\r\n":
                previous -= 1
            if previous >= 0 and output[previous] == ",":
                before_comma = previous - 1
                while before_comma >= 0 and output[before_comma] in " \t\r\n":
                    before_comma -= 1
                # A trailing comma must follow an actual member or element.
                # Leaving malformed empty/double commas in place lets the
                # strict JSON decoder reject them.
                if before_comma >= 0 and output[before_comma] not in "[{,:":
                    output[previous] = " "

        output.append(current)
        index += 1

    return "".join(output)


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidPolicyDocument("duplicate object key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> None:
    raise _InvalidPolicyDocument("non-finite JSON number")


@dataclass(frozen=True)
class OverlayHealth:
    provider: str
    status: str


@dataclass(frozen=True)
class OverlayControlCheck:
    """One bounded, non-secret proof used by the control readiness gate."""

    key: str
    status: str


@dataclass(frozen=True)
class OverlayControlPreflight:
    """Authenticated proof that Headscale can serve enrollment operations."""

    provider: str
    status: str
    checked_at: str
    login_url: str
    enrollment_user_id: int
    policy_mode: str
    node_count: int
    preauth_key_count: int
    checks: tuple[OverlayControlCheck, ...]


@dataclass(frozen=True)
class OverlayNode:
    id: str | None
    name: str
    given_name: str | None
    user_id: str | None
    user: str | None
    ip_addresses: list[str]
    online: bool
    last_seen: str | None
    expiry: str | None
    created_at: str | None
    tags: list[str]
    pre_auth_key_id: str | None = None
    register_method: str | None = None
    # Headscale exposes these as the authoritative route state for a node.
    # Keep them separate from tags so callers cannot mistake advertised routes
    # for approved routes.
    approved_routes: list[str] = field(default_factory=list)
    available_routes: list[str] = field(default_factory=list)
    subnet_routes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CreatedPreAuthKey:
    provider: str
    id: str | None
    key: str = field(repr=False)
    user_id: int
    reusable: bool
    ephemeral: bool
    expiration: str
    acl_tags: list[str]


@dataclass(frozen=True)
class ObservedPreAuthKey:
    id: str
    user_id: int
    reusable: bool
    ephemeral: bool
    used: bool
    expiration: datetime
    created_at: datetime | None
    acl_tags: list[str]


@dataclass(frozen=True)
class PreAuthKeyCreationIntent:
    """Non-secret provider snapshot persisted before a PAK create request."""

    user_id: int
    reusable: bool
    ephemeral: bool
    expiration: datetime
    acl_tags: tuple[str, ...]
    before_key_ids: tuple[str, ...]
    # Supplemental reconciliation evidence only. Provider timestamps do not
    # prove which caller created a key.
    creation_started_at: datetime | None = None


@dataclass(frozen=True)
class CreatedNodeEnrollment:
    provider: str
    login_server: str
    auth_key: str = field(repr=False)
    expiration: str
    provider_key_id: str


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item]


def _bounded_string_list(
    value: Any,
    *,
    max_items: int,
    max_length: int,
) -> list[str]:
    values = _string_list(value)
    if len(values) > max_items or any(len(item) > max_length for item in values):
        raise OverlayResponseError
    return values


def _provider_timestamp(value: Any) -> datetime:
    if isinstance(value, str):
        match = re.fullmatch(
            r"(?P<base>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})"
            r"(?P<fraction>\.\d{1,9})?"
            r"(?P<offset>Z|[+-]\d{2}:\d{2})",
            value,
        )
        if match is None:
            raise OverlayResponseError
        fraction = match.group("fraction") or ""
        if fraction:
            fraction = f".{fraction[1:7]}"
        offset = "+00:00" if match.group("offset") == "Z" else match.group("offset")
        try:
            parsed = datetime.fromisoformat(
                f"{match.group('base')}{fraction}{offset}"
            )
        except ValueError:
            raise OverlayResponseError from None
    elif isinstance(value, dict):
        seconds = value.get("seconds")
        nanos = value.get("nanos", 0)
        if isinstance(seconds, str) and seconds.lstrip("-").isdigit():
            seconds = int(seconds)
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, int)
            or isinstance(nanos, bool)
            or not isinstance(nanos, int)
            or not 0 <= nanos < 1_000_000_000
        ):
            raise OverlayResponseError
        try:
            parsed = datetime.fromtimestamp(seconds, tz=timezone.utc) + timedelta(
                microseconds=nanos // 1_000
            )
        except (OverflowError, OSError, ValueError):
            raise OverlayResponseError from None
    else:
        raise OverlayResponseError
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _optional_provider_timestamp_text(value: Any) -> str | None:
    if value is None:
        return None
    return _provider_timestamp(value).isoformat().replace("+00:00", "Z")


def _provider_bool(raw: Mapping[str, Any], name: str) -> bool:
    value = raw.get(name, False)
    if not isinstance(value, bool):
        raise OverlayResponseError
    return value


class OverlayService:
    """Perform the Phase-1 read and enrollment operations against Headscale.

    A transport can be injected for deterministic unit tests. The client never
    follows redirects, which prevents the management credential being replayed
    to a redirect target.
    """

    MIN_EXPIRATION_SECONDS = 300
    MAX_EXPIRATION_SECONDS = 30 * 24 * 60 * 60
    MAX_RESPONSE_BYTES = 10 * 1024 * 1024
    MAX_POLICY_BYTES = 2 * 1024 * 1024
    MAX_POLICY_DEPTH = 64
    MAX_POLICY_VALUES = 100_000
    PREAUTH_CREATION_CLOCK_SKEW = timedelta(seconds=30)
    PREAUTH_CREATION_WINDOW = timedelta(minutes=2)
    REVOCATION_POLL_ATTEMPTS = 5
    REVOCATION_POLL_INTERVAL_SECONDS = 0.2
    REVOCATION_STABLE_READS = 2

    def __init__(
        self,
        config: OverlaySettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        revocation_poll_attempts: int = REVOCATION_POLL_ATTEMPTS,
        revocation_poll_interval_seconds: float = REVOCATION_POLL_INTERVAL_SECONDS,
    ) -> None:
        if revocation_poll_attempts < self.REVOCATION_STABLE_READS:
            raise ValueError("revocation poll attempts cannot ensure stable read-back")
        if revocation_poll_attempts > 20:
            raise ValueError("revocation poll attempts exceed the safety bound")
        if not 0 <= revocation_poll_interval_seconds <= 5:
            raise ValueError("revocation poll interval is outside the safety bound")
        self.config = config or overlay_settings
        self._transport = transport
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._sleep = sleep or asyncio.sleep
        self._revocation_poll_attempts = revocation_poll_attempts
        self._revocation_poll_interval_seconds = revocation_poll_interval_seconds

    def _require_configuration(self) -> tuple[str, str]:
        if self.config.provider == "disabled":
            raise OverlayDisabledError
        if self.config.provider != "headscale":
            raise OverlayConfigurationError

        base_url = self.config.headscale_url.strip()
        api_key = self.config.headscale_api_key.get_secret_value().strip()
        if not base_url or not api_key:
            raise OverlayConfigurationError
        return base_url, api_key

    def _tls_verify(self) -> bool | ssl.SSLContext:
        if not self.config.verify_tls:
            return False
        ca_file = self.config.headscale_ca_file.strip()
        if not ca_file:
            return True
        try:
            return ssl.create_default_context(cafile=ca_file)
        except (OSError, ssl.SSLError):
            raise OverlayConfigurationError from None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        json: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        base_url, api_key = self._require_configuration()
        headers = {
            "Accept": "application/json",
            "User-Agent": "vpsaggregation-control-plane/overlay-v1",
        }
        if authenticated:
            headers["Authorization"] = f"Bearer {api_key}"

        try:
            async with httpx.AsyncClient(
                base_url=f"{base_url.rstrip('/')}/",
                headers=headers,
                timeout=httpx.Timeout(self.config.timeout_seconds),
                verify=self._tls_verify(),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.request(method, path.lstrip("/"), json=json)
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
        if len(response.content) > self.MAX_RESPONSE_BYTES:
            raise OverlayResponseError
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

    async def _probe_login_url_tls(self) -> None:
        """Probe the public login URL without ever attaching the API key.

        The management API and client login URL may use different hosts.  A
        successful authenticated management request therefore does not prove
        that a Tailscale client can reach a certificate-valid login endpoint.
        Redirects are rejected so a canary cannot silently validate another
        host.
        """
        self._require_configuration()
        login_url = self.config.headscale_login_url.strip()
        if not login_url:
            raise OverlayConfigurationError
        parsed = urlsplit(login_url)
        host = (parsed.hostname or "").lower()
        is_loopback = host == "localhost"
        try:
            import ipaddress

            is_loopback = is_loopback or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if parsed.scheme != "https" and not is_loopback:
            raise OverlayConfigurationError

        try:
            async with httpx.AsyncClient(
                base_url=f"{login_url.rstrip('/')}/",
                headers={
                    "Accept": "application/json",
                    "User-Agent": "vpsaggregation-control-plane/overlay-canary-v1",
                },
                timeout=httpx.Timeout(self.config.timeout_seconds),
                verify=self._tls_verify(),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.get("health")
        except httpx.TimeoutException:
            raise OverlayTimeoutError from None
        except httpx.RequestError:
            raise OverlayUnavailableError from None
        if response.status_code >= 400 or response.is_redirect:
            raise OverlayUpstreamError
        if len(response.content) > self.MAX_RESPONSE_BYTES:
            raise OverlayResponseError

    async def _list_user_ids(self) -> set[int]:
        response = await self._request("GET", "api/v1/user")
        payload = self._json_object(response)
        raw_users = payload.get("users")
        if not isinstance(raw_users, list) or len(raw_users) > 10_000:
            raise OverlayResponseError
        result: set[int] = set()
        for raw_user in raw_users:
            if not isinstance(raw_user, dict):
                raise OverlayResponseError
            user_id = _optional_string(raw_user.get("id"))
            name = _optional_string(raw_user.get("name"))
            if (
                user_id is None
                or not user_id.isdigit()
                or int(user_id) < 1
                or name is None
                or len(name) > 255
                or int(user_id) in result
            ):
                raise OverlayResponseError
            result.add(int(user_id))
        return result

    async def control_preflight(self) -> OverlayControlPreflight:
        """Require all control capabilities used by device enrollment.

        This intentionally does not use Headscale's unauthenticated ``/health``
        endpoint as a readiness signal.  It proves the management credential,
        bounded inventories, the configured enrollment principal, public TLS,
        and readable policy state in one fail-closed operation.
        """
        self._require_configuration()
        enrollment_user_id = self.config.enrollment_user_id
        if enrollment_user_id < 1:
            raise OverlayConfigurationError
        if self.config.policy_mode not in {"file", "database"}:
            raise OverlayConfigurationError

        nodes, preauth_keys, user_ids, _policy, _login = await asyncio.gather(
            self.list_nodes(),
            self.list_preauth_keys(),
            self._list_user_ids(),
            self.read_policy(),
            self._probe_login_url_tls(),
        )
        if enrollment_user_id not in user_ids:
            raise OverlayConfigurationError
        checked_at = self._now()
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        return OverlayControlPreflight(
            provider="headscale",
            status="ready",
            checked_at=checked_at.astimezone(timezone.utc).isoformat().replace(
                "+00:00", "Z"
            ),
            login_url=self.config.headscale_login_url.strip(),
            enrollment_user_id=enrollment_user_id,
            policy_mode=self.config.policy_mode,
            node_count=len(nodes),
            preauth_key_count=len(preauth_keys),
            checks=(
                OverlayControlCheck(key="management_auth", status="pass"),
                OverlayControlCheck(key="node_inventory", status="pass"),
                OverlayControlCheck(key="preauth_inventory", status="pass"),
                OverlayControlCheck(key="enrollment_user", status="pass"),
                OverlayControlCheck(key="login_url_tls", status="pass"),
                OverlayControlCheck(key="policy_readback", status="pass"),
            ),
        )

    async def require_control_ready(self) -> OverlayControlPreflight:
        """Public fail-closed signal for enrollment and dependency gates."""
        return await self.control_preflight()

    async def health(self) -> OverlayHealth:
        await self.require_control_ready()
        return OverlayHealth(provider="headscale", status="healthy")

    async def list_nodes(self) -> list[OverlayNode]:
        response = await self._request("GET", "api/v1/node")
        payload = self._json_object(response)
        raw_nodes = payload.get("nodes")
        if not isinstance(raw_nodes, list) or len(raw_nodes) > 10_000:
            raise OverlayResponseError

        nodes: list[OverlayNode] = []
        for raw_node in raw_nodes:
            if not isinstance(raw_node, dict):
                raise OverlayResponseError
            name = _optional_string(raw_node.get("name"))
            if name is None or len(name) > 255:
                raise OverlayResponseError
            given_name = _optional_string(raw_node.get("givenName"))
            if given_name is not None and len(given_name) > 255:
                raise OverlayResponseError

            raw_user = raw_node.get("user")
            if isinstance(raw_user, dict):
                user_id = _optional_string(raw_user.get("id"))
                user = _optional_string(raw_user.get("name")) or user_id
            else:
                user_id = None
                user = _optional_string(raw_user)

            # Headscale 0.29's Node.Tags is the definitive assigned identity.
            # validTags/request tags are not authority, and duplicates are a
            # malformed read-back rather than something to normalize away.
            tags = _bounded_string_list(
                raw_node.get("tags"), max_items=32, max_length=68
            )
            if len(tags) != len(set(tags)):
                raise OverlayResponseError
            raw_preauth = raw_node.get("preAuthKey")
            pre_auth_key_id = (
                _optional_string(raw_preauth.get("id"))
                if isinstance(raw_preauth, dict)
                else _optional_string(raw_preauth)
            )
            nodes.append(
                OverlayNode(
                    id=_optional_string(raw_node.get("id")),
                    name=name,
                    given_name=given_name,
                    user_id=user_id,
                    user=user,
                    ip_addresses=_bounded_string_list(
                        raw_node.get("ipAddresses"), max_items=8, max_length=64
                    ),
                    online=raw_node.get("online") is True,
                    last_seen=_optional_provider_timestamp_text(raw_node.get("lastSeen")),
                    expiry=_optional_provider_timestamp_text(raw_node.get("expiry")),
                    created_at=_optional_provider_timestamp_text(raw_node.get("createdAt")),
                    tags=tags,
                    pre_auth_key_id=pre_auth_key_id,
                    register_method=_optional_string(raw_node.get("registerMethod")),
                    approved_routes=_bounded_string_list(
                        raw_node.get("approvedRoutes"), max_items=256, max_length=64
                    ),
                    available_routes=_bounded_string_list(
                        raw_node.get("availableRoutes"), max_items=256, max_length=64
                    ),
                    subnet_routes=_bounded_string_list(
                        raw_node.get("subnetRoutes"), max_items=256, max_length=64
                    ),
                )
            )
        return nodes

    async def list_preauth_keys(self) -> list[ObservedPreAuthKey]:
        response = await self._request("GET", "api/v1/preauthkey")
        payload = self._json_object(response)
        raw_keys = payload.get("preAuthKeys", payload.get("pre_auth_keys"))
        if not isinstance(raw_keys, list) or len(raw_keys) > 10_000:
            raise OverlayResponseError

        keys: list[ObservedPreAuthKey] = []
        for raw_key in raw_keys:
            if not isinstance(raw_key, dict):
                raise OverlayResponseError
            key_id = _optional_string(raw_key.get("id"))
            if key_id is None or not key_id.isdigit():
                raise OverlayResponseError
            raw_user = raw_key.get("user")
            user_id = _optional_string(
                raw_user.get("id") if isinstance(raw_user, dict) else raw_user
            )
            if user_id is None or not user_id.isdigit() or int(user_id) < 1:
                raise OverlayResponseError
            expiration = _provider_timestamp(raw_key.get("expiration"))
            raw_created_at = raw_key.get("createdAt", raw_key.get("created_at"))
            created_at = (
                _provider_timestamp(raw_created_at)
                if raw_created_at is not None
                else None
            )
            acl_tags = _bounded_string_list(
                raw_key.get("aclTags", raw_key.get("acl_tags", [])),
                max_items=16,
                max_length=68,
            )
            if len(acl_tags) != len(set(acl_tags)):
                raise OverlayResponseError
            keys.append(
                ObservedPreAuthKey(
                    id=key_id,
                    user_id=int(user_id),
                    reusable=_provider_bool(raw_key, "reusable"),
                    ephemeral=_provider_bool(raw_key, "ephemeral"),
                    used=_provider_bool(raw_key, "used"),
                    expiration=expiration,
                    created_at=created_at,
                    acl_tags=acl_tags,
                )
            )
        return keys

    async def set_approved_routes(
        self,
        node_id: str,
        routes: Sequence[str],
    ) -> list[str]:
        """Set and read back Headscale's approved subnet routes for a node.

        Headscale 0.29 exposes route approval at ``node/{id}/approve_routes``;
        it does not expose a route object with an independent identifier.  The
        read-back is intentional: a successful HTTP response alone must not be
        reported as an effective network change.
        """
        if not node_id.isdigit():
            raise ValueError("Headscale node ID must be an unsigned integer")
        normalized: list[str] = []
        for value in routes:
            if not isinstance(value, str) or len(value) > 64:
                raise ValueError("invalid subnet route")
            try:
                import ipaddress

                canonical = str(ipaddress.ip_network(value, strict=True))
            except ValueError:
                raise ValueError("invalid subnet route") from None
            if canonical not in normalized:
                normalized.append(canonical)
        if len(normalized) > 256:
            raise ValueError("too many subnet routes")

        nodes = await self.list_nodes()
        observed = next((item for item in nodes if item.id == node_id), None)
        if observed is None:
            raise OverlayNotFoundError
        available = set(observed.available_routes)
        current = set(observed.approved_routes)
        if any(route not in available and route not in current for route in normalized):
            raise OverlayUpstreamError

        await self._request(
            "POST",
            f"api/v1/node/{quote(node_id, safe='')}/approve_routes",
            json={"routes": normalized},
        )
        readback = await self.list_nodes()
        verified = next((item for item in readback if item.id == node_id), None)
        if verified is None or set(verified.approved_routes) != set(normalized):
            raise OverlayUpstreamError
        return verified.approved_routes

    async def set_route_approval(
        self,
        node_id: str,
        prefix: str,
        *,
        enabled: bool,
    ) -> list[str]:
        """Enable or withdraw one prefix without clobbering other approvals."""
        nodes = await self.list_nodes()
        observed = next((item for item in nodes if item.id == node_id), None)
        if observed is None:
            raise OverlayNotFoundError
        try:
            import ipaddress

            canonical = str(ipaddress.ip_network(prefix, strict=True))
        except ValueError:
            raise ValueError("invalid subnet route") from None
        desired = set(observed.approved_routes)
        if enabled:
            if canonical not in set(observed.available_routes) and canonical not in desired:
                raise OverlayUpstreamError
            desired.add(canonical)
        else:
            desired.discard(canonical)
        return await self.set_approved_routes(node_id, sorted(desired))

    async def expire_node(self, node_id: str) -> None:
        """Expire one Headscale node immediately without deleting audit state."""
        if not node_id.isdigit():
            raise ValueError("Headscale node ID must be an unsigned integer")
        expiry = self._now()
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        expiry_text = expiry.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
            "+00:00", "Z"
        )
        await self._request(
            "POST",
            f"api/v1/node/{quote(node_id, safe='')}/expire?expiry={quote(expiry_text, safe='')}",
        )

    async def expire_node_verified(self, node_id: str) -> None:
        """Expire a node and require authoritative expired-or-absent read-back."""
        try:
            await self.expire_node(node_id)
        except OverlayNotFoundError:
            pass
        if not await self.node_is_expired_or_absent(node_id):
            raise OverlayUpstreamError

    async def node_is_expired_or_absent(self, node_id: str) -> bool:
        """Read the authoritative node inventory without causing a mutation."""
        if not node_id.isdigit():
            raise ValueError("Headscale node ID must be an unsigned integer")
        observed = next((node for node in await self.list_nodes() if node.id == node_id), None)
        if observed is None:
            return True
        return self._node_is_expired(observed)

    def _node_is_expired(self, observed: OverlayNode) -> bool:
        if not observed.expiry:
            return False
        expires_at = _provider_timestamp(observed.expiry)
        return expires_at <= self._now().astimezone(timezone.utc)

    async def set_node_tags(self, node_id: str, tags: Sequence[str]) -> None:
        if not node_id.isdigit():
            raise ValueError("Headscale node ID must be an unsigned integer")
        normalized = list(dict.fromkeys(tags))
        if (
            len(normalized) > 32
            or len(normalized) != len(tags)
            or any(
                not isinstance(tag, str)
                or not tag.startswith("tag:")
                or len(tag) > 68
                for tag in normalized
            )
        ):
            raise ValueError("Headscale node tags must use the tag: prefix")
        await self._request(
            "POST",
            f"api/v1/node/{quote(node_id, safe='')}/tags",
            json={"tags": normalized},
        )

    async def set_node_tags_verified(
        self,
        node_id: str,
        tags: Sequence[str],
    ) -> OverlayNode:
        """Assign tags and require an exact authoritative inventory read-back."""
        await self.set_node_tags(node_id, tags)
        expected = list(tags)
        matches = [node for node in await self.list_nodes() if node.id == node_id]
        if len(matches) != 1 or matches[0].tags != expected:
            raise OverlayUpstreamError
        return matches[0]

    async def expire_preauth_key(self, key_id: str) -> None:
        if not key_id.isdigit():
            raise ValueError("Headscale pre-auth key ID must be an unsigned integer")
        await self._request("POST", "api/v1/preauthkey/expire", json={"id": key_id})

    async def expire_preauth_key_verified(self, key_id: str) -> None:
        """Expire a PAK and require authoritative inactive read-back."""
        try:
            await self.expire_preauth_key(key_id)
        except OverlayNotFoundError:
            pass
        if not await self.preauth_key_is_expired_or_inactive(key_id):
            raise OverlayUpstreamError

    async def preauth_key_is_expired_or_inactive(self, key_id: str) -> bool:
        """Read whether a PAK is absent, consumed, or past its expiration."""
        if not key_id.isdigit():
            raise ValueError("Headscale pre-auth key ID must be an unsigned integer")
        for observed in await self.list_preauth_keys():
            if observed.id != key_id:
                continue
            if observed.used and not observed.reusable:
                return True
            return observed.expiration <= self._now().astimezone(timezone.utc)
        return True

    async def enrollment_is_revoked(self, key_id: str) -> bool:
        """Confirm both PAK inactivity and expiration of every node it created."""
        if not await self.preauth_key_is_expired_or_inactive(key_id):
            return False
        return all(
            self._node_is_expired(node)
            for node in await self.list_nodes()
            if node.pre_auth_key_id == key_id
        )

    async def revoke_enrollment_verified(self, key_id: str) -> None:
        """Expire a PAK, drain raced nodes, and require stable read-back."""
        try:
            await self.expire_preauth_key(key_id)
        except OverlayNotFoundError:
            pass
        stable_reads = 0
        for attempt in range(self._revocation_poll_attempts):
            active_node_observed = False
            for node in await self.list_nodes():
                if (
                    node.pre_auth_key_id == key_id
                    and node.id is not None
                    and not self._node_is_expired(node)
                ):
                    active_node_observed = True
                    try:
                        await self.expire_node(node.id)
                    except OverlayNotFoundError:
                        pass
            if active_node_observed:
                stable_reads = 0

            # This is intentionally a fresh PAK and node inventory read. Two
            # consecutive successful observations give Headscale a bounded
            # drain window in which to expose a registration that consumed the
            # PAK just before it became inactive.
            if await self.enrollment_is_revoked(key_id):
                stable_reads += 1
                if stable_reads >= self.REVOCATION_STABLE_READS:
                    return
            else:
                stable_reads = 0

            if attempt + 1 < self._revocation_poll_attempts:
                await self._sleep(self._revocation_poll_interval_seconds)
        raise OverlayUpstreamError

    async def prepare_preauth_key_creation(
        self,
        *,
        user_id: int,
        expiration_seconds: int,
        reusable: bool = False,
        ephemeral: bool = False,
        acl_tags: Sequence[str] = (),
    ) -> PreAuthKeyCreationIntent:
        """Read a baseline and freeze the exact non-secret create parameters."""
        if not self.MIN_EXPIRATION_SECONDS <= expiration_seconds <= self.MAX_EXPIRATION_SECONDS:
            raise ValueError("expiration_seconds is outside the supported range")
        tags = list(acl_tags)
        if (
            len(tags) > 16
            or len(tags) != len(set(tags))
            or any(
                not isinstance(tag, str)
                or not tag.startswith("tag:")
                or len(tag) > 68
                for tag in tags
            )
        ):
            raise ValueError("acl_tags are invalid")
        before_ids = tuple(sorted(item.id for item in await self.list_preauth_keys()))
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        creation_started_at = now.astimezone(timezone.utc)
        expiration = (creation_started_at + timedelta(seconds=expiration_seconds)).replace(
            microsecond=0
        )
        return PreAuthKeyCreationIntent(
            user_id=user_id,
            reusable=reusable,
            ephemeral=ephemeral,
            expiration=expiration,
            acl_tags=tuple(tags),
            before_key_ids=before_ids,
            creation_started_at=creation_started_at,
        )

    async def create_preauth_key_from_intent(
        self,
        intent: PreAuthKeyCreationIntent,
    ) -> CreatedPreAuthKey:
        """Execute a PAK create whose provider baseline is already durable."""
        before_ids = set(intent.before_key_ids)
        expiration_text = intent.expiration.isoformat().replace("+00:00", "Z")
        request_body = {
            # Headscale's REST gateway represents uint64 identifiers as JSON
            # strings to avoid precision loss in clients.
            "user": str(intent.user_id),
            "reusable": intent.reusable,
            "ephemeral": intent.ephemeral,
            "expiration": expiration_text,
            "aclTags": list(intent.acl_tags),
        }
        try:
            response = await self._request(
                "POST",
                "api/v1/preauthkey",
                json=request_body,
            )
        except (
            OverlayTimeoutError,
            OverlayUnavailableError,
            OverlayUpstreamError,
        ) as exc:
            candidates = await self._new_preauth_candidates(
                before_ids=before_ids,
                user_id=intent.user_id,
                reusable=intent.reusable,
                ephemeral=intent.ephemeral,
                expiration=intent.expiration,
                acl_tags=intent.acl_tags,
                creation_started_at=intent.creation_started_at,
            )
            cleanup_confirmed = await self._expire_preauth_candidates(candidates)
            raise OverlayMutationOutcomeUnknownError(
                candidate_ids=[item.id for item in candidates],
                cleanup_confirmed=cleanup_confirmed,
            ) from exc
        try:
            payload = self._json_object(response)
        except OverlayResponseError as exc:
            candidates = await self._new_preauth_candidates(
                before_ids=before_ids,
                user_id=intent.user_id,
                reusable=intent.reusable,
                ephemeral=intent.ephemeral,
                expiration=intent.expiration,
                acl_tags=intent.acl_tags,
                creation_started_at=intent.creation_started_at,
            )
            cleanup_confirmed = await self._expire_preauth_candidates(candidates)
            raise OverlayMutationOutcomeUnknownError(
                candidate_ids=[item.id for item in candidates],
                cleanup_confirmed=cleanup_confirmed,
            ) from exc
        raw_key = payload.get("preAuthKey")
        key_id = _optional_string(raw_key.get("id")) if isinstance(raw_key, dict) else None
        key = _optional_string(raw_key.get("key")) if isinstance(raw_key, dict) else None
        if key_id is None or not key_id.isdigit() or key is None:
            candidates = await self._new_preauth_candidates(
                before_ids=before_ids,
                user_id=intent.user_id,
                reusable=intent.reusable,
                ephemeral=intent.ephemeral,
                expiration=intent.expiration,
                acl_tags=intent.acl_tags,
                creation_started_at=intent.creation_started_at,
            )
            cleanup_confirmed = await self._expire_preauth_candidates(candidates)
            raise OverlayMutationOutcomeUnknownError(
                candidate_ids=[item.id for item in candidates],
                cleanup_confirmed=cleanup_confirmed,
            )

        try:
            after = await self.list_preauth_keys()
        except OverlayServiceError as exc:
            cleanup_confirmed = await self._expire_preauth_candidates_by_id((key_id,))
            raise OverlayMutationOutcomeUnknownError(
                candidate_ids=(key_id,),
                cleanup_confirmed=cleanup_confirmed,
            ) from exc
        observed = next((item for item in after if item.id == key_id), None)
        if (
            observed is None
            or key_id in before_ids
            or not self._preauth_matches(
                observed,
                user_id=intent.user_id,
                reusable=intent.reusable,
                ephemeral=intent.ephemeral,
                expiration=intent.expiration,
                acl_tags=intent.acl_tags,
            )
        ):
            try:
                await self.expire_preauth_key_verified(key_id)
            except (OverlayServiceError, ValueError) as exc:
                raise OverlayMutationOutcomeUnknownError(
                    candidate_ids=(key_id,),
                    cleanup_confirmed=False,
                ) from exc
            raise OverlayUpstreamError

        return CreatedPreAuthKey(
            provider="headscale",
            id=observed.id,
            key=key,
            user_id=observed.user_id,
            reusable=observed.reusable,
            ephemeral=observed.ephemeral,
            expiration=observed.expiration.isoformat().replace("+00:00", "Z"),
            acl_tags=observed.acl_tags,
        )

    async def create_preauth_key(
        self,
        *,
        user_id: int,
        expiration_seconds: int,
        reusable: bool = False,
        ephemeral: bool = False,
        acl_tags: Sequence[str] = (),
    ) -> CreatedPreAuthKey:
        intent = await self.prepare_preauth_key_creation(
            user_id=user_id,
            expiration_seconds=expiration_seconds,
            reusable=reusable,
            ephemeral=ephemeral,
            acl_tags=acl_tags,
        )
        return await self.create_preauth_key_from_intent(intent)

    async def preauth_key_creation_candidates(
        self,
        intent: PreAuthKeyCreationIntent,
    ) -> list[ObservedPreAuthKey]:
        """Find exact post-baseline candidates, including a consumed one-use PAK."""
        before_ids = set(intent.before_key_ids)
        return [
            item
            for item in await self.list_preauth_keys()
            if item.id not in before_ids
            and self._preauth_created_in_window(item, intent.creation_started_at)
            and self._preauth_matches(
                item,
                user_id=intent.user_id,
                reusable=intent.reusable,
                ephemeral=intent.ephemeral,
                expiration=intent.expiration,
                acl_tags=intent.acl_tags,
                require_unused=False,
            )
        ]

    @staticmethod
    def _preauth_matches(
        observed: ObservedPreAuthKey,
        *,
        user_id: int,
        reusable: bool,
        ephemeral: bool,
        expiration: datetime,
        acl_tags: Sequence[str],
        require_unused: bool = True,
    ) -> bool:
        return (
            observed.user_id == user_id
            and observed.reusable is reusable
            and observed.ephemeral is ephemeral
            and (observed.used is False or not require_unused)
            and observed.expiration == expiration
            and observed.acl_tags == list(acl_tags)
        )

    def _preauth_created_in_window(
        self,
        observed: ObservedPreAuthKey,
        creation_started_at: datetime | None,
    ) -> bool:
        """Use provider time only to exclude clearly unrelated candidates."""
        if observed.created_at is None or creation_started_at is None:
            return True
        observed_at = observed.created_at
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        observed_at = observed_at.astimezone(timezone.utc)
        started_at = creation_started_at
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        started_at = started_at.astimezone(timezone.utc)
        return (
            started_at - self.PREAUTH_CREATION_CLOCK_SKEW
            <= observed_at
            <= started_at + self.PREAUTH_CREATION_WINDOW
        )

    async def _new_preauth_candidates(
        self,
        *,
        before_ids: set[str],
        user_id: int,
        reusable: bool,
        ephemeral: bool,
        expiration: datetime,
        acl_tags: Sequence[str],
        creation_started_at: datetime | None,
    ) -> list[ObservedPreAuthKey]:
        try:
            after = await self.list_preauth_keys()
        except OverlayServiceError:
            return []
        return [
            item
            for item in after
            if item.id not in before_ids
            and self._preauth_created_in_window(item, creation_started_at)
            and self._preauth_matches(
                item,
                user_id=user_id,
                reusable=reusable,
                ephemeral=ephemeral,
                expiration=expiration,
                acl_tags=acl_tags,
            )
        ]

    async def _expire_preauth_candidates(
        self,
        candidates: Sequence[ObservedPreAuthKey],
    ) -> bool:
        # An exact single candidate can be attributed to this serialized intent.
        # Multiple matches require reconciliation; deleting all would be unsafe.
        if len(candidates) != 1:
            return False
        return await self._expire_preauth_candidates_by_id(
            tuple(item.id for item in candidates)
        )

    async def _expire_preauth_candidates_by_id(
        self,
        candidate_ids: Sequence[str],
    ) -> bool:
        if not candidate_ids:
            return False
        cleanup_confirmed = True
        for key_id in candidate_ids:
            try:
                await self.expire_preauth_key_verified(key_id)
            except (OverlayServiceError, ValueError):
                cleanup_confirmed = False
        return cleanup_confirmed

    async def create_node_enrollment(self) -> CreatedNodeEnrollment:
        """Create the short-lived, one-use credential used by the installer."""
        user_id = self.config.enrollment_user_id
        login_server = self.config.headscale_login_url.strip()
        if user_id < 1 or not login_server:
            raise OverlayConfigurationError

        key = await self.create_preauth_key(
            user_id=user_id,
            expiration_seconds=self.config.enrollment_expiration_seconds,
        )
        return CreatedNodeEnrollment(
            provider=key.provider,
            login_server=login_server,
            auth_key=key.key,
            expiration=key.expiration,
            provider_key_id=key.id or "",
        )

    @staticmethod
    def _policy_text(policy: Mapping[str, Any]) -> str:
        return json_module.dumps(policy, indent=2, sort_keys=True) + "\n"

    @classmethod
    def _parse_policy_document(cls, raw_policy: str) -> dict[str, Any]:
        try:
            raw_size = len(raw_policy.encode("utf-8"))
        except UnicodeEncodeError:
            raise OverlayResponseError from None
        if raw_size > cls.MAX_POLICY_BYTES:
            raise OverlayResponseError

        try:
            normalized = _normalize_hujson(raw_policy)
            parsed = json_module.loads(
                normalized,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise OverlayResponseError from None
        if not isinstance(parsed, dict):
            raise OverlayResponseError

        value_count = 0
        pending: list[tuple[Any, int]] = [(parsed, 1)]
        while pending:
            value, depth = pending.pop()
            value_count += 1
            if value_count > cls.MAX_POLICY_VALUES:
                raise OverlayResponseError
            if isinstance(value, dict):
                if depth > cls.MAX_POLICY_DEPTH:
                    raise OverlayResponseError
                pending.extend((item, depth + 1) for item in value.values())
            elif isinstance(value, list):
                if depth > cls.MAX_POLICY_DEPTH:
                    raise OverlayResponseError
                pending.extend((item, depth + 1) for item in value)
            elif isinstance(value, float) and not math.isfinite(value):
                raise OverlayResponseError
            elif not isinstance(value, (str, int, float, bool, type(None))):
                raise OverlayResponseError
        return parsed

    async def check_policy(self, policy: Mapping[str, Any]) -> None:
        """Ask the pinned Headscale API to parse and validate a compiled policy."""
        await self._request(
            "POST",
            "api/v1/policy/check",
            json={"policy": self._policy_text(policy)},
        )

    async def read_policy(self) -> dict[str, Any]:
        """Read the provider policy and normalize its bounded HuJSON payload.

        Headscale returns the policy document as a string.  Refuse an
        unparseable document instead of treating a successful HTTP status as
        proof that the intended policy is active.
        """
        response = await self._request("GET", "api/v1/policy")
        payload = self._json_object(response)
        raw_policy = payload.get("policy")
        if not isinstance(raw_policy, str):
            raise OverlayResponseError
        return self._parse_policy_document(raw_policy)

    async def publish_policy(self, policy: Mapping[str, Any]) -> dict[str, Any]:
        """Publish only when Headscale is explicitly configured for database policy mode."""
        if self.config.policy_mode != "database":
            raise OverlayConfigurationError
        await self.check_policy(policy)
        await self._request(
            "PUT",
            "api/v1/policy",
            json={"policy": self._policy_text(policy)},
        )
        observed = await self.read_policy()
        try:
            expected = json_module.loads(self._policy_text(policy))
        except (TypeError, ValueError):
            raise OverlayResponseError from None
        if observed != expected:
            raise OverlayUpstreamError
        return observed
