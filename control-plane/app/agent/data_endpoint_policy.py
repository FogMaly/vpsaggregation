"""Fail-closed transport policy for provider data-plane endpoints.

Plain HTTP is acceptable only when the destination is loopback (local test or
same-host reverse proxy).  An address inside a Tailnet range is not proof that
ordinary TCP was opened through tailscaled, so remote cleartext endpoints must
be authorized by the separate identity-bound LocalAPI path.  Everything else
must use HTTPS. A caller-supplied path label is deliberately not trusted.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Iterable
from urllib.parse import unquote, urlsplit


OVERLAY_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)

REVERSE_RELAY_NODE_ID = re.compile(r"[a-z][a-z0-9-]{0,55}")
REVERSE_RELAY_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def reverse_relay_base(origin: str, node_id: str) -> str:
    """Build the public route associated with one provisioned relay identity."""
    if not origin.startswith("https://") or not REVERSE_RELAY_HOST.fullmatch(origin[8:]):
        raise ValueError("Reverse relay origin must be a canonical HTTPS domain")
    if not REVERSE_RELAY_NODE_ID.fullmatch(node_id):
        raise ValueError("Invalid reverse relay node ID")
    return f"{origin}/r/{node_id}"


def is_reverse_relay_endpoint(url: str, origin: str, node_id: str | None = None) -> bool:
    try:
        parsed = urlsplit(url)
        parts = parsed.path.split("/")
        if len(parts) < 5 or parts[1] != "r" or parts[3] != "agent":
            return False
        routed_node_id = parts[2]
        if node_id is not None and routed_node_id != node_id:
            return False
        base = reverse_relay_base(origin, routed_node_id)
        return (
            url.startswith(f"{base}/agent/")
            and not parsed.query
            and not parsed.fragment
            and not any(ord(char) < 33 or ord(char) == 127 for char in url)
            and all(
                value not in {"", ".", ".."} and "/" not in value and "\\" not in value
                for value in map(unquote, parts[4:])
            )
        )
    except ValueError:
        return False


def has_reverse_relay_path(url: str) -> bool:
    try:
        return urlsplit(url).path.startswith("/r/")
    except ValueError:
        return False


def is_overlay_address(value: str) -> bool:
    """Return whether *value* is an IP inside a supported Overlay range."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return any(
        address.version == network.version and address in network
        for network in OVERLAY_NETWORKS
    )


def is_loopback_host(value: str) -> bool:
    """Return whether a URL hostname is explicitly local to the caller."""
    hostname = value.strip().rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def is_safe_data_endpoint(value: str, *, allow_loopback: bool = True) -> bool:
    """Validate URL shape and require TLS for every generic remote endpoint.

    This generic predicate deliberately does not bless cleartext CGNAT/ULA
    destinations.  Only an authority-created ``tailscale_localapi`` candidate
    may use remote HTTP, and that candidate is validated and dialled through a
    root-owned tailscaled Unix socket by the consumer.
    """
    if not value or any(
        ord(character) < 0x20 or ord(character) == 0x7F
        for character in value
    ):
        return False
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return False
    try:
        parsed.port
    except ValueError:
        return False
    if is_loopback_host(parsed.hostname):
        return allow_loopback
    return parsed.scheme == "https"


def is_safe_control_endpoint(value: str) -> bool:
    """Require authenticated control-plane traffic to use TLS or loopback.

    API requests may contain a query string, but credentials in URL authority,
    fragments, malformed ports, and cleartext remote control links are always
    rejected.  WireGuard data endpoints have a separate explicit policy; the
    public control API is deliberately stricter.
    """
    if not value or any(
        ord(character) < 0x20 or ord(character) == 0x7F
        for character in value
    ):
        return False
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        return False
    try:
        parsed.port
    except ValueError:
        return False
    return parsed.scheme == "https" or is_loopback_host(parsed.hostname)


def data_endpoint_path_type(value: str) -> str:
    """Classify an endpoint from its URL, never from caller-supplied metadata."""
    parsed = urlsplit(value)
    hostname = parsed.hostname or ""
    if is_loopback_host(hostname):
        return "unknown"
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return "advertised"
    if is_overlay_address(str(address)):
        return "overlay"
    if address.is_private:
        return "lan"
    if address.is_global:
        return "public"
    return "unknown"


def data_endpoint_transport_security(value: str) -> str:
    """Describe only transport protection proven by the endpoint URL itself.

    A Tailnet-looking address is routing information, not cryptographic
    evidence.  WireGuard is therefore never inferred here; the authoritative
    LocalAPI candidate builder attaches that evidence after identity checks.
    """
    parsed = urlsplit(value)
    hostname = parsed.hostname or ""
    if is_loopback_host(hostname):
        return "local"
    if parsed.scheme == "https":
        return "tls"
    return "unprotected"


def is_safe_provider_bind_host(value: str) -> bool:
    """Restrict the cleartext provider listener to loopback or Overlay IPs."""
    host = value.strip().rstrip(".")
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or is_overlay_address(str(address))


_SAFE_PROVIDER_ENDPOINT_PATH_RE = re.compile(
    r"^(?:/r/[A-Za-z0-9._-]{1,64})?(?:/agent(?:/[A-Za-z0-9._:%/+-]*)?)?$"
)


def _canonical_host_token(value: str) -> str:
    raw = str(value or "").strip().strip("[]").rstrip(".").lower()
    if not raw:
        return ""
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return raw


def is_authorized_provider_endpoint_for_node(
    value: str,
    *,
    node_ip: str | None,
    allow_loopback_http: bool = False,
    allowed_relay_hosts: Iterable[str] = (),
) -> bool:
    """Validate that a provider endpoint hint uses HTTPS (outside local loopback tests),
    has a strict agent/relay path, and points ONLY to the node's registered address
    or an explicitly approved control-plane relay host (preventing SSRF/loopback hijack).
    """
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    ):
        return False
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return False
    try:
        parsed.port
    except ValueError:
        return False

    raw_path = parsed.path or ""
    if ".." in raw_path.split("/") or not _SAFE_PROVIDER_ENDPOINT_PATH_RE.fullmatch(raw_path):
        return False

    endpoint_host = _canonical_host_token(parsed.hostname)
    if not endpoint_host:
        return False

    try:
        ep_ip = ipaddress.ip_address(endpoint_host)
    except ValueError:
        ep_ip = None

    if ep_ip is not None:
        if ep_ip.is_unspecified or ep_ip.is_multicast or ep_ip.is_link_local:
            return False

    if parsed.scheme == "http":
        if not (allow_loopback_http and is_loopback_host(endpoint_host)):
            return False
    elif is_loopback_host(endpoint_host) and not allow_loopback_http:
        return False

    allowed_hosts: set[str] = set()
    registered = _canonical_host_token(node_ip or "")
    if registered:
        allowed_hosts.add(registered)
    for host in allowed_relay_hosts:
        tok = _canonical_host_token(host)
        if tok:
            allowed_hosts.add(tok)

    if not allowed_hosts:
        return False
    return endpoint_host in allowed_hosts
