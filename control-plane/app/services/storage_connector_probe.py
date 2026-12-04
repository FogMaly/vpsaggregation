"""Safe connectivity probes for WebDAV, S3-compatible, and HTTP storage."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import socket
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from app.core.config import settings
from app.models.storage_connector import (
    StorageConnectorCredentials,
    StorageConnectorKind,
    StorageConnectorORM,
    normalize_egress_cidrs,
    normalize_egress_hostname,
    normalize_egress_hostnames,
)


class StorageConnectorProbeError(Exception):
    code = "probe_failed"


class StorageConnectorConfigurationError(StorageConnectorProbeError):
    code = "configuration_error"


class StorageConnectorEgressDeniedError(StorageConnectorProbeError):
    code = "egress_denied"


class StorageConnectorTimeoutError(StorageConnectorProbeError):
    code = "timeout"


class StorageConnectorUnavailableError(StorageConnectorProbeError):
    code = "unavailable"


class StorageConnectorAuthenticationError(StorageConnectorProbeError):
    code = "authentication_failed"


class StorageConnectorUpstreamError(StorageConnectorProbeError):
    code = "upstream_rejected"


class StorageConnectorResponseError(StorageConnectorProbeError):
    code = "invalid_response"


@dataclass(frozen=True)
class StorageProbeResult:
    capacity_total_bytes: Optional[int] = None
    capacity_available_bytes: Optional[int] = None

    @property
    def capacity_used_bytes(self) -> Optional[int]:
        if self.capacity_total_bytes is None or self.capacity_available_bytes is None:
            return None
        return max(self.capacity_total_bytes - self.capacity_available_bytes, 0)


@dataclass(frozen=True)
class _PinnedTarget:
    url: str
    host_header: str
    sni_hostname: str


Resolver = Callable[[str, int], Awaitable[Sequence[str]]]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

METADATA_HOSTNAMES = frozenset(
    {
        "instance-data.ec2.internal",
        "metadata.google",
        "metadata.google.internal",
        "metadata.goog",
    }
)
METADATA_NETWORKS: tuple[IPNetwork, ...] = tuple(
    ipaddress.ip_network(value)
    for value in (
        "100.100.100.200/32",
        "169.254.169.254/32",
        "169.254.170.2/32",
        "169.254.170.23/32",
        "fd00:ec2::254/128",
    )
)


async def _default_resolver(hostname: str, port: int) -> Sequence[str]:
    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(
        hostname,
        port,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    return tuple(str(record[4][0]) for record in records)


def _secret(credentials: StorageConnectorCredentials, field_name: str) -> str:
    value = getattr(credentials, field_name)
    return value.get_secret_value() if value is not None else ""


def _encoded_path(*parts: Optional[str]) -> str:
    segments: list[str] = []
    for value in parts:
        if not value:
            continue
        segments.extend(part for part in value.replace("\\", "/").split("/") if part)
    return "/" + "/".join(quote(unquote(part), safe="-_.~") for part in segments)


def connector_target_url(connector: StorageConnectorORM, *, include_bucket: bool = False) -> str:
    parsed = urlsplit(connector.endpoint_url)
    path = _encoded_path(
        parsed.path,
        connector.base_path,
        connector.bucket if include_bucket else None,
    )
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _stored_string_list(value: Optional[str]) -> list[str]:
    if not value:
        return []
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        raise StorageConnectorConfigurationError from None
    if not isinstance(decoded, list) or any(not isinstance(item, str) for item in decoded):
        raise StorageConnectorConfigurationError
    return decoded


def _connector_egress_policy(
    connector: StorageConnectorORM,
) -> tuple[tuple[IPNetwork, ...], frozenset[str]]:
    try:
        cidr_values = normalize_egress_cidrs(
            _stored_string_list(connector.egress_allow_cidrs_json)
        )
        hostname_values = normalize_egress_hostnames(
            _stored_string_list(connector.egress_allow_hostnames_json)
        )
        networks = tuple(ipaddress.ip_network(value) for value in cidr_values)
    except ValueError:
        raise StorageConnectorConfigurationError from None
    return networks, frozenset(hostname_values)


def _normalize_resolved_address(value: str) -> IPAddress:
    if not isinstance(value, str) or "%" in value:
        raise StorageConnectorEgressDeniedError
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise StorageConnectorEgressDeniedError from None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_metadata_address(address: IPAddress) -> bool:
    return any(
        address.version == network.version and address in network
        for network in METADATA_NETWORKS
    )


def _address_is_authorized(
    address: IPAddress,
    *,
    hostname_authorized: bool,
    allowed_networks: tuple[IPNetwork, ...],
) -> bool:
    if (
        address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or _is_metadata_address(address)
    ):
        return False
    if address.is_global:
        return True
    if not hostname_authorized:
        return False
    return any(
        address.version == network.version and address in network
        for network in allowed_networks
    )


def _authority(hostname: str, port: Optional[int]) -> str:
    authority = f"[{hostname}]" if ":" in hostname else hostname
    return f"{authority}:{port}" if port is not None else authority


def _pinned_authority(address: IPAddress, port: Optional[int]) -> str:
    return _authority(str(address), port)


def _normalize_logical_hostname(value: str) -> str:
    if "%" in value:
        raise ValueError
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return normalize_egress_hostname(value)


def s3_sigv4_headers(
    *,
    url: str,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    session_token: str = "",
    now: datetime,
    method: str = "HEAD",
    payload_hash: str | None = None,
) -> dict[str, str]:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    parsed = urlsplit(url)
    canonical_uri = parsed.path or "/"
    canonical_query = parsed.query
    normalized_method = method.strip().upper()
    if not normalized_method or any(
        not (character.isascii() and (character.isupper() or character == "-"))
        for character in normalized_method
    ):
        raise StorageConnectorConfigurationError
    if payload_hash is None:
        payload_hash = hashlib.sha256(b"").hexdigest()
    payload_hash = payload_hash.strip().lower()
    if len(payload_hash) != 64 or any(
        character not in "0123456789abcdef" for character in payload_hash
    ):
        raise StorageConnectorConfigurationError
    try:
        logical_host = _authority(
            _normalize_logical_hostname(parsed.hostname or ""),
            parsed.port,
        ).lower()
    except ValueError:
        raise StorageConnectorConfigurationError from None

    signed_header_values = {
        "host": logical_host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        signed_header_values["x-amz-security-token"] = session_token

    signed_header_names = sorted(signed_header_values)
    canonical_headers = "".join(
        f"{name}:{signed_header_values[name].strip()}\n" for name in signed_header_names
    )
    signed_headers = ";".join(signed_header_names)
    canonical_request = "\n".join(
        [
            normalized_method,
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    def sign(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    date_key = sign(("AWS4" + secret_access_key).encode("utf-8"), date_stamp)
    region_key = sign(date_key, region)
    service_key = sign(region_key, "s3")
    signing_key = sign(service_key, "aws4_request")
    signature = hmac.new(
        signing_key,
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    headers = {
        "Host": signed_header_values["host"],
        "X-Amz-Content-Sha256": payload_hash,
        "X-Amz-Date": amz_date,
        "Authorization": (
            "AWS4-HMAC-SHA256 "
            f"Credential={access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if session_token:
        headers["X-Amz-Security-Token"] = session_token
    return headers


class StorageConnectorProbe:
    MAX_WEBDAV_RESPONSE_BYTES = 1024 * 1024
    MAX_CAPACITY_BYTES = (2**63) - 1

    def __init__(
        self,
        *,
        timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
        resolver: Resolver | None = None,
        environment: str | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.transport = transport
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.resolver = resolver or _default_resolver
        self.environment = environment if environment is not None else settings.environment

    async def probe(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
    ) -> StorageProbeResult:
        try:
            kind = StorageConnectorKind(connector.kind)
        except ValueError:
            raise StorageConnectorConfigurationError from None
        if kind == StorageConnectorKind.WEBDAV:
            return await self._probe_webdav(connector, credentials)
        if kind == StorageConnectorKind.S3:
            return await self._probe_s3(connector, credentials)
        return await self._probe_http(connector, credentials)

    async def _pin_target(
        self,
        connector: StorageConnectorORM,
        url: str,
    ) -> _PinnedTarget:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise StorageConnectorConfigurationError
        try:
            port = parsed.port
        except ValueError:
            raise StorageConnectorConfigurationError from None
        if self.environment.strip().lower() == "production":
            if parsed.scheme != "https" or not connector.verify_tls:
                raise StorageConnectorConfigurationError

        try:
            hostname = _normalize_logical_hostname(parsed.hostname)
        except ValueError:
            raise StorageConnectorConfigurationError from None
        try:
            endpoint_address = ipaddress.ip_address(hostname)
        except ValueError:
            endpoint_address = None

        allowed_networks, allowed_hostnames = _connector_egress_policy(connector)
        if endpoint_address is None and hostname in METADATA_HOSTNAMES:
            raise StorageConnectorEgressDeniedError

        if endpoint_address is not None:
            resolved_values: Sequence[str] = (str(endpoint_address),)
        else:
            try:
                resolved_values = await self.resolver(
                    hostname,
                    port or (443 if parsed.scheme == "https" else 80),
                )
            except StorageConnectorProbeError:
                raise
            except Exception:
                raise StorageConnectorUnavailableError from None

        if not resolved_values:
            raise StorageConnectorUnavailableError

        hostname_authorized = endpoint_address is None and hostname in allowed_hostnames
        addresses: list[IPAddress] = []
        for value in resolved_values:
            address = _normalize_resolved_address(value)
            if not _address_is_authorized(
                address,
                hostname_authorized=hostname_authorized,
                allowed_networks=allowed_networks,
            ):
                raise StorageConnectorEgressDeniedError
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            raise StorageConnectorUnavailableError

        selected = addresses[0]
        pinned_url = urlunsplit(
            (
                parsed.scheme,
                _pinned_authority(selected, port),
                parsed.path,
                parsed.query,
                "",
            )
        )
        return _PinnedTarget(
            url=pinned_url,
            host_header=_authority(hostname, port),
            sni_hostname=hostname,
        )

    async def _request(
        self,
        connector: StorageConnectorORM,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        content: Optional[bytes] = None,
        max_response_bytes: Optional[int] = None,
    ) -> bytes:
        target = await self._pin_target(connector, url)
        request_headers = {
            "Accept": "*/*",
            "User-Agent": "vpsaggregation-control-plane/storage-connector-v1",
            **(headers or {}),
        }
        request_headers.setdefault("Host", target.host_header)
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds),
                verify=connector.verify_tls,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                async with client.stream(
                    method,
                    target.url,
                    headers=request_headers,
                    content=content,
                    extensions={"sni_hostname": target.sni_hostname},
                ) as response:
                    if response.is_redirect:
                        raise StorageConnectorUpstreamError
                    if response.status_code in {401, 403}:
                        raise StorageConnectorAuthenticationError
                    if response.status_code >= 400:
                        raise StorageConnectorUpstreamError

                    if max_response_bytes is None:
                        return b""
                    declared_length = response.headers.get("content-length")
                    if declared_length:
                        try:
                            if int(declared_length) > max_response_bytes:
                                raise StorageConnectorResponseError
                        except ValueError:
                            raise StorageConnectorResponseError from None

                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > max_response_bytes:
                            raise StorageConnectorResponseError
                        body.extend(chunk)
                    return bytes(body)
        except httpx.TimeoutException:
            raise StorageConnectorTimeoutError from None
        except httpx.RequestError:
            raise StorageConnectorUnavailableError from None

    def _authorization_headers(
        self,
        credentials: StorageConnectorCredentials,
    ) -> dict[str, str]:
        bearer_token = _secret(credentials, "bearer_token")
        if bearer_token:
            return {"Authorization": f"Bearer {bearer_token}"}

        username = credentials.username or ""
        password = _secret(credentials, "password")
        if username or password:
            if not username or not password:
                raise StorageConnectorConfigurationError
            encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            return {"Authorization": f"Basic {encoded}"}
        return {}

    async def _probe_http(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
    ) -> StorageProbeResult:
        await self._request(
            connector,
            "HEAD",
            connector_target_url(connector),
            headers=self._authorization_headers(credentials),
        )
        return StorageProbeResult()

    async def _probe_webdav(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
    ) -> StorageProbeResult:
        body = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<d:propfind xmlns:d="DAV:"><d:prop>'
            b'<d:quota-available-bytes/><d:quota-used-bytes/>'
            b'</d:prop></d:propfind>'
        )
        response_content = await self._request(
            connector,
            "PROPFIND",
            connector_target_url(connector),
            headers={
                "Depth": "0",
                "Content-Type": "application/xml; charset=utf-8",
                **self._authorization_headers(credentials),
            },
            content=body,
            max_response_bytes=self.MAX_WEBDAV_RESPONSE_BYTES,
        )
        return self._parse_webdav_capacity(response_content)

    async def _probe_s3(
        self,
        connector: StorageConnectorORM,
        credentials: StorageConnectorCredentials,
    ) -> StorageProbeResult:
        if not connector.bucket:
            raise StorageConnectorConfigurationError
        access_key_id = _secret(credentials, "access_key_id")
        secret_access_key = _secret(credentials, "secret_access_key")
        if not access_key_id or not secret_access_key:
            raise StorageConnectorConfigurationError
        url = connector_target_url(connector, include_bucket=True)
        headers = s3_sigv4_headers(
            url=url,
            region=connector.region or "us-east-1",
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            session_token=_secret(credentials, "session_token"),
            now=self.now(),
        )
        await self._request(connector, "HEAD", url, headers=headers)
        return StorageProbeResult()

    def _parse_webdav_capacity(self, content: bytes) -> StorageProbeResult:
        normalized_content = content.upper()
        if b"<!DOCTYPE" in normalized_content or b"<!ENTITY" in normalized_content:
            raise StorageConnectorResponseError
        try:
            root = ET.fromstring(content)
        except (ET.ParseError, ValueError):
            raise StorageConnectorResponseError from None

        quota: dict[str, int] = {}
        for element in root.iter():
            local_name = element.tag.rsplit("}", 1)[-1].lower()
            if local_name not in {"quota-available-bytes", "quota-used-bytes"}:
                continue
            text = (element.text or "").strip()
            try:
                value = int(text)
            except ValueError:
                raise StorageConnectorResponseError from None
            if value < 0 or value > self.MAX_CAPACITY_BYTES:
                raise StorageConnectorResponseError
            quota.setdefault(local_name, value)

        available = quota.get("quota-available-bytes")
        used = quota.get("quota-used-bytes")
        if available is None and used is None:
            return StorageProbeResult()
        if available is None or used is None:
            return StorageProbeResult(capacity_available_bytes=available)
        total = available + used
        if total > self.MAX_CAPACITY_BYTES:
            raise StorageConnectorResponseError
        return StorageProbeResult(
            capacity_total_bytes=total,
            capacity_available_bytes=available,
        )
