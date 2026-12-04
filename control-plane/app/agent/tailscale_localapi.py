"""Fail-closed Linux client for the Tailscale LocalAPI data path.

This module intentionally talks only to a root-owned Unix socket.  It never
uses an HTTP proxy, DNS resolver, or ordinary TCP fallback.  A data-plane
caller must provide the Headscale identities it expects; merely using an IP
from the CGNAT range is not accepted as proof that a connection is encrypted.
"""
from __future__ import annotations

import errno
import http.client
import ipaddress
import json
import os
import re
import socket
import stat
import struct
import sys
from dataclasses import dataclass
from typing import Any, BinaryIO, Iterable
from urllib.parse import urlencode


LOCALAPI_HOST = "local-tailscaled.sock"
DEFAULT_SOCKET_PATHS = (
    "/run/tailscale/tailscaled.sock",
    "/var/run/tailscale/tailscaled.sock",
)
DEFAULT_TIMEOUT_SECONDS = 3.0
MAX_JSON_BYTES = 256 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_HEADER_COUNT = 100
MAX_UNIX_SOCKET_PATH_BYTES = 107
MAX_PEER_ID = (1 << 63) - 1

_PEER_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")
_HEADER_NAME_RE = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")


class TailscaleLocalAPIError(RuntimeError):
    """A LocalAPI failure with a stable, non-secret machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        # ``error_code`` is convenient for status/report serializers without
        # requiring them to parse exception text.
        self.error_code = code


@dataclass(frozen=True)
class TailscaleLocalStatus:
    """Minimal, non-secret evidence returned by a verified status request."""

    backend_state: str
    self_peer_id: str
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class TailscalePeerIdentity:
    """A Headscale peer identity verified by LocalAPI whois."""

    peer_id: str
    address: str


class TailscaleDialStream:
    """Read/write stream backed by a successful LocalAPI ``ts-dial`` upgrade.

    Reads go through the buffered reader that parsed the upgrade response, so
    bytes arriving in the same packet as the HTTP 101 response are not lost.
    Writes always go to the already-upgraded Unix-socket connection.
    """

    def __init__(
        self,
        connection: socket.socket,
        reader: BinaryIO,
        *,
        peer_id: str,
        peer_address: str,
        self_peer_id: str,
        identity_verification: str = "pre_and_post_dial",
    ) -> None:
        self._connection = connection
        self._reader = reader
        self.peer_id = peer_id
        self.peer_address = peer_address
        self.self_peer_id = self_peer_id
        self.identity_verification = identity_verification
        self._closed = False
        self._reader_claimed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def fileno(self) -> int:
        return self._connection.fileno()

    def gettimeout(self) -> float | None:
        return self._connection.gettimeout()

    def settimeout(self, value: float | None) -> None:
        self._connection.settimeout(value)

    def makefile(
        self,
        mode: str = "r",
        buffering: int | None = None,
        *,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> BinaryIO:
        """Hand the preserved upgrade reader to one HTTP response parser.

        The provider request itself is written with :meth:`sendall`.  Only a
        binary reader is exposed here because creating a fresh file object
        from the socket would lose bytes already buffered while parsing the
        LocalAPI 101 response.
        """
        del buffering, encoding, errors, newline
        if mode not in {"r", "rb"}:
            raise ValueError("ts-dial makefile supports one binary reader only")
        if self._closed:
            raise ValueError("I/O operation on closed ts-dial stream")
        if self._reader_claimed:
            raise ValueError("ts-dial response reader has already been claimed")
        self._reader_claimed = True
        return self._reader

    def recv(self, size: int, flags: int = 0) -> bytes:
        if flags:
            raise ValueError("flags are not supported by the buffered ts-dial stream")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError("receive size must be a non-negative integer")
        if size == 0:
            return b""
        read1 = getattr(self._reader, "read1", None)
        return read1(size) if read1 is not None else self._reader.read(size)

    def read(self, size: int = -1) -> bytes:
        return self._reader.read(size)

    def readinto(self, buffer: bytearray | memoryview) -> int:
        value = self.recv(len(buffer))
        memoryview(buffer)[: len(value)] = value
        return len(value)

    def send(self, value: bytes | bytearray | memoryview, flags: int = 0) -> int:
        if flags:
            raise ValueError("flags are not supported by the ts-dial stream")
        return self._connection.send(value)

    def sendall(self, value: bytes | bytearray | memoryview, flags: int = 0) -> None:
        if flags:
            raise ValueError("flags are not supported by the ts-dial stream")
        self._connection.sendall(value)

    def write(self, value: bytes | bytearray | memoryview) -> int:
        self.sendall(value)
        return len(value)

    def flush(self) -> None:
        return None

    def shutdown(self, how: int = socket.SHUT_RDWR) -> None:
        self._connection.shutdown(how)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._reader.close()
        finally:
            self._connection.close()

    def __enter__(self) -> "TailscaleDialStream":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:  # noqa: ANN001
        self.close()


def _raise(code: str, message: str) -> None:
    raise TailscaleLocalAPIError(code, message)


def _normalize_expected_peer_id(value: object) -> str:
    if isinstance(value, bool):
        _raise("expected_peer_id_invalid", "expected Headscale peer ID is invalid")
    if isinstance(value, int):
        normalized = str(value)
    elif isinstance(value, str) and value == value.strip():
        normalized = value
    else:
        _raise("expected_peer_id_invalid", "expected Headscale peer ID is invalid")
    if not _PEER_ID_RE.fullmatch(normalized) or int(normalized) > MAX_PEER_ID:
        _raise("expected_peer_id_invalid", "expected Headscale peer ID is invalid")
    return normalized


def _normalize_response_peer_id(value: object) -> str:
    if isinstance(value, bool):
        _raise("peer_identity_invalid", "LocalAPI returned an invalid peer identity")
    if isinstance(value, int):
        normalized = str(value)
    elif isinstance(value, str) and value == value.strip():
        normalized = value
    else:
        _raise("peer_identity_invalid", "LocalAPI returned an invalid peer identity")
    if not _PEER_ID_RE.fullmatch(normalized) or int(normalized) > MAX_PEER_ID:
        _raise("peer_identity_invalid", "LocalAPI returned an invalid peer identity")
    return normalized


def _normalize_target_address(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or "%" in value:
        _raise("target_address_invalid", "target must be an unscoped literal IP address")
    if len(value) > 64 or any(ord(character) < 0x21 or ord(character) == 0x7F for character in value):
        _raise("target_address_invalid", "target must be an unscoped literal IP address")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        _raise("target_address_invalid", "target must be an unscoped literal IP address")
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:
        _raise("target_address_invalid", "target address is not a remote Overlay address")
    return address.compressed


def _normalize_port(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        _raise("target_port_invalid", "target port must be between 1 and 65535")
    return value


def _json_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON object key")
        result[name] = value
    return result


def _socket_error_code(error: BaseException) -> str:
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "localapi_timeout"
    if isinstance(error, PermissionError) or (
        isinstance(error, OSError) and error.errno in {errno.EACCES, errno.EPERM}
    ):
        return "socket_permission_denied"
    if isinstance(error, FileNotFoundError) or (
        isinstance(error, OSError) and error.errno == errno.ENOENT
    ):
        return "socket_not_found"
    if isinstance(error, OSError) and error.errno in {
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EPIPE,
        errno.ENOTCONN,
    }:
        return "localapi_unavailable"
    return "localapi_io_error"


class TailscaleLocalAPIClient:
    """Verify Headscale identity and establish data connections via tailscaled."""

    def __init__(
        self,
        socket_path: str | os.PathLike[str] | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_json_bytes: int = MAX_JSON_BYTES,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError("timeout must be greater than zero and at most 30 seconds")
        if (
            isinstance(max_json_bytes, bool)
            or not isinstance(max_json_bytes, int)
            or not 1024 <= max_json_bytes <= 4 * 1024 * 1024
        ):
            raise ValueError("max_json_bytes must be between 1024 and 4194304")
        if socket_path is not None and not isinstance(os.fspath(socket_path), str):
            raise TypeError("socket_path must be a text filesystem path")
        self._socket_path = os.fspath(socket_path) if socket_path is not None else None
        self.timeout = float(timeout)
        self.max_json_bytes = max_json_bytes

    def _paths(self) -> Iterable[str]:
        if self._socket_path is not None:
            return (self._socket_path,)
        return DEFAULT_SOCKET_PATHS

    @staticmethod
    def _validate_path_text(path: str) -> None:
        if (
            not path
            or not os.path.isabs(path)
            or path != os.path.normpath(path)
            or any(ord(character) < 0x20 or ord(character) == 0x7F for character in path)
        ):
            _raise("socket_path_invalid", "LocalAPI socket path is not a canonical absolute path")
        try:
            encoded = os.fsencode(path)
        except UnicodeEncodeError:
            _raise("socket_path_invalid", "LocalAPI socket path cannot be encoded")
        if len(encoded) > MAX_UNIX_SOCKET_PATH_BYTES:
            _raise("socket_path_invalid", "LocalAPI socket path is too long")

    @staticmethod
    def _lstat_socket(path: str) -> os.stat_result:
        try:
            metadata = os.lstat(path)
        except OSError as exc:
            code = _socket_error_code(exc)
            _raise(code, "LocalAPI socket could not be inspected")
        if not stat.S_ISSOCK(metadata.st_mode):
            _raise("socket_type_invalid", "LocalAPI path is not a Unix socket")
        if metadata.st_uid != 0:
            _raise("socket_owner_untrusted", "LocalAPI socket is not owned by root")
        return metadata

    def discover_socket_path(self) -> str:
        """Return a verified socket pathname without opening a connection."""
        missing = False
        for path in self._paths():
            self._validate_path_text(path)
            try:
                self._lstat_socket(path)
            except TailscaleLocalAPIError as exc:
                if exc.code == "socket_not_found":
                    missing = True
                    continue
                raise
            return path
        if missing:
            _raise("socket_not_found", "Tailscale LocalAPI socket was not found")
        _raise("socket_not_found", "Tailscale LocalAPI socket was not found")

    @staticmethod
    def _verify_peer_credentials(connection: socket.socket) -> None:
        if not sys.platform.startswith("linux") or not hasattr(socket, "SO_PEERCRED"):
            _raise("platform_unsupported", "Linux SO_PEERCRED is required for LocalAPI")
        credential_size = struct.calcsize("3i")
        try:
            raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credential_size)
            pid, uid, _gid = struct.unpack("3i", raw)
        except (OSError, struct.error) as exc:
            code = _socket_error_code(exc)
            if code == "localapi_io_error":
                code = "socket_peer_credentials_unavailable"
            _raise(code, "LocalAPI socket peer credentials could not be verified")
        if pid <= 0 or uid != 0:
            _raise("socket_peer_untrusted", "LocalAPI server process is not trusted")

    def _connect(self) -> socket.socket:
        path = self.discover_socket_path()
        before = self._lstat_socket(path)
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(path)
            after = self._lstat_socket(path)
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                _raise("socket_changed", "LocalAPI socket changed while connecting")
            self._verify_peer_credentials(connection)
            return connection
        except TailscaleLocalAPIError:
            connection.close()
            raise
        except OSError as exc:
            connection.close()
            _raise(_socket_error_code(exc), "LocalAPI socket connection failed")

    @staticmethod
    def _request_bytes(method: str, target: str, headers: dict[str, str] | None = None) -> bytes:
        if method not in {"GET", "POST"}:
            raise ValueError("unsupported LocalAPI method")
        if (
            not target.startswith("/localapi/v0/")
            or len(target) > 2048
            or any(ord(character) < 0x21 or ord(character) == 0x7F for character in target)
        ):
            _raise("request_target_invalid", "LocalAPI request target is invalid")
        lines = [
            f"{method} {target} HTTP/1.1",
            f"Host: {LOCALAPI_HOST}",
            "User-Agent: VPSAggregation-LocalAPI/1",
        ]
        for name, value in (headers or {}).items():
            if (
                not name
                or not _HEADER_NAME_RE.fullmatch(name.encode("ascii", errors="strict"))
                or not value
                or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
            ):
                _raise("request_header_invalid", "LocalAPI request header is invalid")
            lines.append(f"{name}: {value}")
        return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")

    def _request_json(self, target: str) -> dict[str, Any]:
        connection = self._connect()
        response: http.client.HTTPResponse | None = None
        try:
            connection.sendall(
                self._request_bytes(
                    "GET",
                    target,
                    {
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    },
                )
            )
            response = http.client.HTTPResponse(connection, method="GET")
            response.begin()
            header_size = sum(
                len(name.encode("ascii", errors="replace"))
                + len(value.encode("latin-1", errors="replace"))
                + 4
                for name, value in response.headers.raw_items()
            )
            if header_size > MAX_HEADER_BYTES:
                _raise("localapi_response_too_large", "LocalAPI response headers exceeded their bound")
            if 300 <= response.status <= 399:
                _raise("localapi_redirect_rejected", "LocalAPI redirects are not permitted")
            if response.status != 200:
                _raise("localapi_http_error", "LocalAPI returned a non-success status")
            content_types = response.headers.get_all("Content-Type", [])
            if len(content_types) != 1:
                _raise("localapi_response_invalid", "LocalAPI response has ambiguous content type")
            content_type = content_types[0].partition(";")[0].strip().lower()
            if content_type != "application/json":
                _raise("localapi_response_invalid", "LocalAPI response is not JSON")
            content_encodings = response.headers.get_all("Content-Encoding", [])
            if len(content_encodings) > 1 or (
                content_encodings and content_encodings[0].strip().lower() not in {"", "identity"}
            ):
                _raise("localapi_response_invalid", "encoded LocalAPI responses are not accepted")

            content_lengths = response.headers.get_all("Content-Length", [])
            transfer_encodings = response.headers.get_all("Transfer-Encoding", [])
            expected_length: int | None = None
            if len(content_lengths) > 1 or (content_lengths and transfer_encodings):
                _raise("localapi_response_invalid", "ambiguous LocalAPI response framing")
            if content_lengths:
                length = content_lengths[0]
                if not length.isascii() or not length.isdigit():
                    _raise("localapi_response_invalid", "invalid LocalAPI response length")
                expected_length = int(length)
                if expected_length > self.max_json_bytes:
                    _raise("localapi_response_too_large", "LocalAPI JSON response exceeded its bound")
            if transfer_encodings and (
                len(transfer_encodings) != 1 or transfer_encodings[0].strip().lower() != "chunked"
            ):
                _raise("localapi_response_invalid", "unsupported LocalAPI response framing")

            body = response.read(self.max_json_bytes + 1)
            if len(body) > self.max_json_bytes:
                _raise("localapi_response_too_large", "LocalAPI JSON response exceeded its bound")
            if expected_length is not None and len(body) != expected_length:
                _raise("localapi_response_invalid", "LocalAPI JSON response was truncated")
            try:
                value = json.loads(
                    body.decode("utf-8"),
                    object_pairs_hook=_json_without_duplicate_keys,
                )
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
                _raise("localapi_json_invalid", "LocalAPI returned invalid JSON")
            if not isinstance(value, dict):
                _raise("localapi_json_invalid", "LocalAPI JSON root must be an object")
            return value
        except TailscaleLocalAPIError:
            raise
        except (socket.timeout, TimeoutError):
            _raise("localapi_timeout", "LocalAPI request timed out")
        except http.client.HTTPException:
            _raise("localapi_response_invalid", "LocalAPI returned an invalid HTTP response")
        except OSError as exc:
            _raise(_socket_error_code(exc), "LocalAPI request failed")
        finally:
            if response is not None:
                response.close()
            connection.close()

    def status(self, *, expected_self_peer_id: str) -> TailscaleLocalStatus:
        """Verify tailscaled is running as the expected Headscale node."""
        expected = _normalize_expected_peer_id(expected_self_peer_id)
        raw = self._request_json("/localapi/v0/status?peers=false")
        if raw.get("BackendState") != "Running":
            _raise("backend_not_running", "tailscaled backend is not running")
        self_value = raw.get("Self")
        if not isinstance(self_value, dict):
            _raise("self_identity_invalid", "LocalAPI status has no self identity")
        actual = _normalize_response_peer_id(self_value.get("ID"))
        if actual != expected:
            _raise("self_identity_mismatch", "LocalAPI self identity does not match the expected Headscale node")

        raw_addresses = self_value.get("TailscaleIPs")
        if not isinstance(raw_addresses, list) or not raw_addresses or len(raw_addresses) > 16:
            _raise("self_identity_invalid", "LocalAPI status has invalid self addresses")
        addresses: list[str] = []
        for raw_address in raw_addresses:
            if not isinstance(raw_address, str) or "%" in raw_address:
                _raise("self_identity_invalid", "LocalAPI status has invalid self addresses")
            try:
                address = ipaddress.ip_address(raw_address).compressed
            except ValueError:
                _raise("self_identity_invalid", "LocalAPI status has invalid self addresses")
            if address in addresses:
                _raise("self_identity_invalid", "LocalAPI status has duplicate self addresses")
            addresses.append(address)
        return TailscaleLocalStatus(
            backend_state="Running",
            self_peer_id=actual,
            addresses=tuple(addresses),
        )

    def whois(self, address: str, *, expected_peer_id: str) -> TailscalePeerIdentity:
        """Verify that a literal Tailnet address belongs to one Headscale peer."""
        target = _normalize_target_address(address)
        expected = _normalize_expected_peer_id(expected_peer_id)
        parsed_address = ipaddress.ip_address(target)
        whois_address = f"[{target}]:0" if parsed_address.version == 6 else f"{target}:0"
        raw = self._request_json(
            "/localapi/v0/whois?" + urlencode({"addr": whois_address})
        )
        node = raw.get("Node")
        if not isinstance(node, dict):
            _raise("peer_identity_invalid", "LocalAPI whois has no peer node")
        actual = _normalize_response_peer_id(node.get("ID"))
        try:
            stable_id = _normalize_response_peer_id(node.get("StableID"))
        except TailscaleLocalAPIError as exc:
            if exc.code != "peer_identity_invalid":
                raise
            _raise("peer_not_headscale", "LocalAPI whois did not return a Headscale stable identity")
        if stable_id != actual:
            _raise("peer_not_headscale", "LocalAPI whois did not return a Headscale stable identity")
        if actual != expected:
            _raise("peer_identity_mismatch", "LocalAPI peer identity does not match the expected Headscale node")

        raw_addresses = node.get("Addresses")
        if not isinstance(raw_addresses, list) or not raw_addresses or len(raw_addresses) > 32:
            _raise("peer_identity_invalid", "LocalAPI whois has invalid peer addresses")
        exact_addresses: set[str] = set()
        for raw_address in raw_addresses:
            if not isinstance(raw_address, str) or "%" in raw_address:
                _raise("peer_identity_invalid", "LocalAPI whois has invalid peer addresses")
            try:
                network = ipaddress.ip_network(raw_address, strict=True)
            except ValueError:
                _raise("peer_identity_invalid", "LocalAPI whois has invalid peer addresses")
            if network.prefixlen == network.max_prefixlen:
                exact_addresses.add(network.network_address.compressed)
        if target not in exact_addresses:
            _raise("peer_address_mismatch", "LocalAPI peer identity does not own the exact target address")
        return TailscalePeerIdentity(peer_id=actual, address=target)

    @staticmethod
    def _read_upgrade_response(connection: socket.socket) -> tuple[BinaryIO, dict[str, list[str]], int]:
        reader = connection.makefile("rb", buffering=8192)
        total = 0
        try:
            status_line = reader.readline(MAX_HEADER_BYTES + 1)
            total += len(status_line)
            if (
                not status_line.endswith(b"\r\n")
                or len(status_line) > MAX_HEADER_BYTES
                or b"\x00" in status_line
                or any(byte < 0x20 and byte != 0x09 for byte in status_line[:-2])
                or any(byte > 0x7E for byte in status_line[:-2])
            ):
                _raise("dial_response_invalid", "LocalAPI dial returned an invalid status line")
            parts = status_line[:-2].split(b" ", 2)
            if len(parts) < 2 or parts[0] != b"HTTP/1.1" or not re.fullmatch(rb"[0-9]{3}", parts[1]):
                _raise("dial_response_invalid", "LocalAPI dial returned an invalid status line")
            status = int(parts[1])
            headers: dict[str, list[str]] = {}
            count = 0
            while True:
                remaining = MAX_HEADER_BYTES - total
                if remaining <= 0:
                    _raise("dial_response_too_large", "LocalAPI dial headers exceeded their bound")
                line = reader.readline(remaining + 1)
                total += len(line)
                if len(line) > remaining:
                    _raise("dial_response_too_large", "LocalAPI dial headers exceeded their bound")
                if not line.endswith(b"\r\n"):
                    _raise("dial_response_invalid", "LocalAPI dial returned truncated headers")
                if line == b"\r\n":
                    break
                count += 1
                if count > MAX_HEADER_COUNT or line[:1] in {b" ", b"\t"}:
                    _raise("dial_response_invalid", "LocalAPI dial returned invalid headers")
                name, separator, raw_value = line[:-2].partition(b":")
                if not separator or not _HEADER_NAME_RE.fullmatch(name):
                    _raise("dial_response_invalid", "LocalAPI dial returned invalid headers")
                raw_value = raw_value.strip(b" \t")
                if any(byte < 0x20 and byte != 0x09 for byte in raw_value) or 0x7F in raw_value:
                    _raise("dial_response_invalid", "LocalAPI dial returned invalid headers")
                try:
                    value = raw_value.decode("ascii")
                except UnicodeDecodeError:
                    _raise("dial_response_invalid", "LocalAPI dial returned invalid headers")
                headers.setdefault(name.decode("ascii").lower(), []).append(value)
            return reader, headers, status
        except Exception:
            reader.close()
            raise

    def dial_peer(
        self,
        address: str,
        port: int,
        *,
        expected_peer_id: str,
        expected_self_peer_id: str,
    ) -> TailscaleDialStream:
        """Return a stream only after identity checks and a real ts-dial 101.

        ``Dial-Self`` is deliberately rejected.  Tailscale's Go client normally
        follows that response with an ordinary TCP connection, which would
        defeat the encryption proof required by VPSAggregation.
        """
        target = _normalize_target_address(address)
        target_port = _normalize_port(port)
        expected_peer = _normalize_expected_peer_id(expected_peer_id)
        expected_self = _normalize_expected_peer_id(expected_self_peer_id)
        if expected_peer == expected_self:
            _raise("dial_self_rejected", "provider and consumer Headscale identities must differ")

        local_status = self.status(expected_self_peer_id=expected_self)
        identity = self.whois(target, expected_peer_id=expected_peer)
        connection = self._connect()
        reader: BinaryIO | None = None
        try:
            connection.sendall(
                self._request_bytes(
                    "POST",
                    "/localapi/v0/dial",
                    {
                        # tailscaled's handler currently checks the lower-case
                        # token value literally, so keep this exact spelling.
                        "Connection": "upgrade",
                        "Upgrade": "ts-dial",
                        "Dial-Host": target,
                        "Dial-Port": str(target_port),
                        "Dial-Network": "tcp",
                        "Content-Length": "0",
                    },
                )
            )
            reader, headers, status = self._read_upgrade_response(connection)
            dial_self = any(value.strip().lower() == "true" for value in headers.get("dial-self", []))
            if dial_self or status == 200:
                _raise("dial_self_rejected", "tailscaled refused to proxy this address through the Overlay")
            if 300 <= status <= 399:
                _raise("localapi_redirect_rejected", "LocalAPI redirects are not permitted")
            if status != 101:
                _raise("dial_rejected", "tailscaled did not establish the Overlay connection")

            upgrades = headers.get("upgrade", [])
            connections = {
                token.strip().lower()
                for value in headers.get("connection", [])
                for token in value.split(",")
                if token.strip()
            }
            if len(upgrades) != 1 or upgrades[0].strip().lower() != "ts-dial" or "upgrade" not in connections:
                _raise("dial_upgrade_invalid", "LocalAPI dial response did not confirm ts-dial")
            content_lengths = headers.get("content-length", [])
            if headers.get("transfer-encoding") or len(content_lengths) > 1 or (
                content_lengths and content_lengths[0].strip() != "0"
            ):
                _raise("dial_response_invalid", "LocalAPI upgrade response has ambiguous body framing")
            # Re-read the authoritative mapping after the connection exists
            # but before returning it to code that can construct or send a
            # Provider bearer token. This closes the practical reassignment
            # window between the pre-dial whois and the ts-dial 101.
            post_dial_identity = self.whois(target, expected_peer_id=expected_peer)
            if post_dial_identity != identity:
                _raise(
                    "post_dial_peer_identity_changed",
                    "LocalAPI peer identity changed while establishing ts-dial",
                )
            return TailscaleDialStream(
                connection,
                reader,
                peer_id=post_dial_identity.peer_id,
                peer_address=post_dial_identity.address,
                self_peer_id=local_status.self_peer_id,
                identity_verification="pre_and_post_dial",
            )
        except TailscaleLocalAPIError:
            if reader is not None:
                reader.close()
            connection.close()
            raise
        except (socket.timeout, TimeoutError):
            if reader is not None:
                reader.close()
            connection.close()
            _raise("localapi_timeout", "LocalAPI dial timed out")
        except (OSError, http.client.HTTPException) as exc:
            if reader is not None:
                reader.close()
            connection.close()
            _raise(_socket_error_code(exc), "LocalAPI dial failed")


# Short alias for call sites while retaining a descriptive class name in docs.
TailscaleLocalAPI = TailscaleLocalAPIClient


__all__ = [
    "DEFAULT_SOCKET_PATHS",
    "TailscaleDialStream",
    "TailscaleLocalAPI",
    "TailscaleLocalAPIClient",
    "TailscaleLocalAPIError",
    "TailscaleLocalStatus",
    "TailscalePeerIdentity",
]
