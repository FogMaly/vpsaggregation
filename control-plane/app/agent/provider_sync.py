"""
Sync provider file manifests and inventory into the control plane.

The provider file server exposes data. This sync helper tells the broker what the
provider can serve so transfer requests can be matched to it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

from app.agent.data_endpoint_policy import (
    is_overlay_address,
    is_safe_control_endpoint,
    is_safe_data_endpoint,
)
from app.agent.provider_server import DEFAULT_CHUNK_SIZE, FileCatalog

DEFAULT_PROTOCOLS = "http_range"
MAX_REMOTE_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_CONTROL_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_CONTROL_ERROR_BYTES = 64 * 1024
CONTROL_USER_AGENT = "VPSAggregation-DataPlane/0.2.0"
_SHA256_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")


class SyncError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def _content_hash(value: Any) -> str:
    match = _SHA256_RE.fullmatch(str(value or "").strip())
    if match is None:
        raise SyncError("manifest content_hash must be a SHA-256 digest")
    return f"sha256:{match.group(1).lower()}"


def _manifest_size(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**63:
        raise SyncError("manifest size_bytes must be a non-negative 64-bit integer")
    return value


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _open_direct(
    request: urllib.request.Request,
    *,
    timeout: int,
    ca_file: Optional[str] = None,
):
    effective_ca = (
        (ca_file or "").strip()
        or os.environ.get("VPSAGG_CONTROL_CA_FILE", "").strip()
        or None
    )
    handlers: list[Any] = [urllib.request.ProxyHandler({}), _RejectRedirects()]
    if effective_ca is not None:
        context = ssl.create_default_context(cafile=effective_ca)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        handlers.insert(1, urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(request, timeout=timeout)


def request_json(
    method: str,
    url: str,
    payload: Optional[dict[str, Any]] = None,
    api_key: Optional[str] = None,
    node_token: Optional[str] = None,
    timeout: int = 20,
    *,
    ca_file: Optional[str] = None,
) -> Any:
    if not is_safe_control_endpoint(url):
        raise SyncError("control-plane requests require HTTPS outside loopback")
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "User-Agent": CONTROL_USER_AGENT,
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if node_token:
        headers["X-Node-Token"] = node_token
    elif api_key:
        headers["X-API-Key"] = api_key
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener_kwargs: dict[str, Any] = {"ca_file": ca_file} if ca_file else {}
    try:
        with _open_direct(request, timeout=timeout, **opener_kwargs) as response:
            response_body = response.read(MAX_CONTROL_RESPONSE_BYTES + 1)
            if len(response_body) > MAX_CONTROL_RESPONSE_BYTES:
                raise SyncError("control plane returned an oversized response")
            if not response_body:
                return None
            try:
                return json.loads(response_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SyncError("control plane returned invalid JSON") from exc
    except urllib.error.HTTPError as exc:
        exc.read(MAX_CONTROL_ERROR_BYTES)
        raise SyncError(
            f"control-plane {method} failed: HTTP {exc.code}",
            status_code=int(exc.code),
        ) from exc
    except urllib.error.URLError as exc:
        raise SyncError(f"control-plane {method} request failed") from exc


def load_local_manifests(root: Path, provider_id: str) -> list[dict[str, Any]]:
    catalog = FileCatalog(root)
    catalog.refresh()
    return catalog.manifests(created_by=provider_id)


def load_remote_manifests(
    manifest_url: str,
    timeout: int = 20,
    *,
    manifest_token: Optional[str] = None,
) -> list[dict[str, Any]]:
    if not is_safe_data_endpoint(manifest_url):
        raise SyncError(
            "provider manifest URL must use HTTPS or loopback"
        )
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if manifest_token:
        headers["Authorization"] = f"Bearer {manifest_token}"
    request = urllib.request.Request(manifest_url, headers=headers, method="GET")
    try:
        with _open_direct(request, timeout=timeout) as response:
            raw = response.read(MAX_REMOTE_MANIFEST_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise SyncError(
            f"provider manifest request failed: HTTP {int(exc.code)}"
        ) from exc
    except urllib.error.URLError as exc:
        raise SyncError("provider manifest request failed") from exc
    if len(raw) > MAX_REMOTE_MANIFEST_BYTES:
        raise SyncError("provider manifest response is too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError("provider manifest endpoint returned invalid JSON") from exc
    if not isinstance(payload, list):
        raise SyncError("provider manifest endpoint did not return a list")
    if not all(isinstance(item, dict) for item in payload):
        raise SyncError("provider manifest endpoint returned invalid items")
    return payload


def endpoint_for_content(endpoint_base: str, content_hash: str) -> str:
    base = endpoint_base.rstrip("/")
    quoted_hash = urllib.parse.quote(content_hash, safe=":")
    endpoint = f"{base}/agent/files/{quoted_hash}"
    if not is_safe_provider_endpoint_advertisement(endpoint):
        raise SyncError(
            "provider endpoint advertisement must use HTTPS, a literal Overlay IP, or loopback"
        )
    return endpoint


def is_safe_provider_endpoint_advertisement(value: str) -> bool:
    """Validate an untrusted Provider endpoint hint without blessing its path.

    A Provider must be able to report the literal Tailnet address on which it
    listens, before the control plane has rebuilt an identity-bound LocalAPI
    candidate.  This predicate therefore permits cleartext only for a literal
    supported Overlay IP (or loopback lab endpoint).  It is intentionally not
    used by Consumers and conveys no WireGuard or peer-identity assurance.
    """
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        return False
    if is_safe_data_endpoint(value):
        return True
    parsed = urllib.parse.urlsplit(value)
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/")
    ):
        return False
    try:
        parsed.port
    except ValueError:
        return False
    # ``is_overlay_address`` parses a literal IP. DNS names, RFC1918 ranges,
    # public addresses, and textual mesh suffixes therefore fail closed.
    return is_overlay_address(parsed.hostname)


def expiry_timestamp(expires_seconds: Optional[int]) -> Optional[str]:
    if not expires_seconds:
        return None
    return (datetime.utcnow() + timedelta(seconds=expires_seconds)).isoformat()


def sync_manifests(
    manifests: Iterable[dict[str, Any]],
    control_url: str,
    provider_id: str,
    endpoint_base: str,
    api_key: Optional[str] = None,
    node_token: Optional[str] = None,
    protocols: str = DEFAULT_PROTOCOLS,
    max_bandwidth_mbps: Optional[float] = None,
    current_load: float = 0.0,
    expires_seconds: Optional[int] = None,
    data_plane_sequence: Optional[int] = None,
    data_plane_release_sha256: Optional[str] = None,
    data_plane_process_id: Optional[int] = None,
    data_plane_process_started_at_unix: Optional[int] = None,
    dry_run: bool = False,
    ca_file: Optional[str] = None,
) -> dict[str, Any]:
    control = control_url.rstrip("/")
    expires_at = expiry_timestamp(expires_seconds)
    ca_kwargs: dict[str, Any] = {"ca_file": ca_file} if ca_file else {}
    results: list[dict[str, Any]] = []
    generation = {
        "data_plane_sequence": data_plane_sequence,
        "data_plane_release_sha256": data_plane_release_sha256,
        "data_plane_process_id": data_plane_process_id,
        "data_plane_process_started_at_unix": data_plane_process_started_at_unix,
    }
    if any(value is not None for value in generation.values()) and not all(
        value is not None for value in generation.values()
    ):
        raise SyncError("data-plane generation fields must be supplied together")

    for manifest in manifests:
        if not isinstance(manifest, dict):
            raise SyncError("manifest items must be objects")
        content_hash = _content_hash(manifest.get("content_hash"))
        size_bytes = _manifest_size(manifest.get("size_bytes", 0))
        manifest_payload = {
            "content_hash": content_hash,
            "size_bytes": size_bytes,
            "file_name": manifest.get("file_name"),
            "mime_type": manifest.get("mime_type"),
            "chunk_size": manifest.get("chunk_size") or DEFAULT_CHUNK_SIZE,
            "chunk_hashes_json": manifest.get("chunk_hashes_json"),
            "created_by": manifest.get("created_by") or provider_id,
            "metadata_json": manifest.get("metadata_json"),
        }
        inventory_payload = {
            "content_hash": content_hash,
            "available_chunks_json": manifest.get("available_chunks_json"),
            "protocols": protocols,
            "endpoint_hint": endpoint_for_content(endpoint_base, content_hash),
            "max_bandwidth_mbps": max_bandwidth_mbps,
            "current_load": current_load,
            "status": "available",
            "expires_at": expires_at,
        }
        if all(value is not None for value in generation.values()):
            inventory_payload.update(generation)

        if dry_run:
            results.append({"manifest": manifest_payload, "inventory": inventory_payload})
            continue

        inventory_url = (
            f"{control}/providers/{urllib.parse.quote(provider_id, safe='')}/inventory"
        )
        manifest_result = None
        manifest_action = "reused"
        try:
            # The common multi-replica path must not try to rewrite the
            # canonical manifest owned by the first Provider.  Domain access
            # is still enforced by the inventory endpoint.
            inventory_result = request_json(
                "POST",
                inventory_url,
                inventory_payload,
                api_key=api_key,
                node_token=node_token,
                **ca_kwargs,
            )
        except SyncError as exc:
            if exc.status_code != 404:
                raise
            # A first Provider has no manifest to reference yet.  Create its
            # node-owned manifest, then retry the inventory declaration.  A
            # missing Provider node or any authorization failure still fails
            # closed on one of these two authoritative API calls.
            try:
                manifest_result = request_json(
                    "POST",
                    f"{control}/files/manifests",
                    manifest_payload,
                    api_key=api_key,
                    node_token=node_token,
                    **ca_kwargs,
                )
                manifest_action = "created"
            except SyncError as manifest_exc:
                if manifest_exc.status_code != 403:
                    raise
                # Another Provider may have won the create race and become the
                # canonical owner.  The inventory retry below remains the
                # authority for domain membership and content visibility.
                manifest_action = "reused_after_create_race"
            inventory_result = request_json(
                "POST",
                inventory_url,
                inventory_payload,
                api_key=api_key,
                node_token=node_token,
                **ca_kwargs,
            )
        results.append(
            {
                "manifest": manifest_result,
                "manifest_action": manifest_action,
                "inventory": inventory_result,
            }
        )

    return {"provider_id": provider_id, "synced": len(results), "items": results}


def sync_root(
    root: Path,
    control_url: str,
    provider_id: str,
    endpoint_base: str,
    **kwargs,
) -> dict[str, Any]:
    return sync_manifests(
        load_local_manifests(root, provider_id),
        control_url=control_url,
        provider_id=provider_id,
        endpoint_base=endpoint_base,
        **kwargs,
    )


def sync_manifest_url(
    manifest_url: str,
    control_url: str,
    provider_id: str,
    endpoint_base: str,
    timeout: int = 20,
    manifest_token: Optional[str] = None,
    **kwargs,
) -> dict[str, Any]:
    return sync_manifests(
        load_remote_manifests(
            manifest_url,
            timeout=timeout,
            manifest_token=manifest_token,
        ),
        control_url=control_url,
        provider_id=provider_id,
        endpoint_base=endpoint_base,
        **kwargs,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync provider manifests and inventory to the control plane")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--root", type=Path, help="Local provider shared directory to scan")
    source.add_argument("--manifest-url", help="Provider /agent/manifest URL to read")
    parser.add_argument(
        "--manifest-token",
        default=os.environ.get("VPSAGG_PROVIDER_MANIFEST_TOKEN"),
        help="Bearer token used only for the Provider manifest request",
    )
    parser.add_argument("--control-url", default=os.environ.get("VPSAGG_CONTROL_URL", "http://127.0.0.1:34011"), help="Control-plane API base URL")
    parser.add_argument("--provider-id", default=os.environ.get("VPSAGG_NODE_ID"), required=not os.environ.get("VPSAGG_NODE_ID"), help="Provider node_id")
    parser.add_argument("--endpoint-base", default=os.environ.get("VPSAGG_PROVIDER_ENDPOINT"), required=not os.environ.get("VPSAGG_PROVIDER_ENDPOINT"), help="Public Provider agent base URL")
    parser.add_argument("--api-key", default=os.environ.get("VPSAGG_NODE_API_KEY"), help="Node API key for control plane")
    parser.add_argument("--node-token", default=os.environ.get("VPSAGG_NODE_TOKEN"), help="Per-node control-plane token")
    parser.add_argument("--protocols", default=DEFAULT_PROTOCOLS, help="Comma-separated provider protocols")
    parser.add_argument("--max-bandwidth-mbps", type=float, default=None, help="Declared provider max bandwidth")
    parser.add_argument("--current-load", type=float, default=0.0, help="Current provider load, 0-1")
    parser.add_argument("--expires-seconds", type=int, default=None, help="Optional inventory TTL")
    parser.add_argument("--timeout", type=int, default=20, help="HTTP timeout seconds")
    parser.add_argument("--dry-run", action="store_true", help="Print payloads without sending them")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print output JSON")
    args = parser.parse_args()

    try:
        if args.root:
            result = sync_root(
                args.root,
                control_url=args.control_url,
                provider_id=args.provider_id,
                endpoint_base=args.endpoint_base,
                api_key=args.api_key,
                node_token=args.node_token,
                protocols=args.protocols,
                max_bandwidth_mbps=args.max_bandwidth_mbps,
                current_load=args.current_load,
                expires_seconds=args.expires_seconds,
                dry_run=args.dry_run,
            )
        else:
            result = sync_manifest_url(
                args.manifest_url,
                control_url=args.control_url,
                provider_id=args.provider_id,
                endpoint_base=args.endpoint_base,
                timeout=args.timeout,
                manifest_token=args.manifest_token,
                api_key=args.api_key,
                node_token=args.node_token,
                protocols=args.protocols,
                max_bandwidth_mbps=args.max_bandwidth_mbps,
                current_load=args.current_load,
                expires_seconds=args.expires_seconds,
                dry_run=args.dry_run,
            )
    except SyncError as exc:
        print(json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps({"success": True, **result}, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
