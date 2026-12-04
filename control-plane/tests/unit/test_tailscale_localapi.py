from __future__ import annotations

import json
import os
import socket
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

import pytest

from app.agent import tailscale_localapi as localapi


RequestHandler = Callable[[socket.socket, bytes], None]


def _read_request(connection: socket.socket) -> bytes:
    request = bytearray()
    while b"\r\n\r\n" not in request:
        block = connection.recv(4096)
        if not block:
            break
        request.extend(block)
        if len(request) > 32 * 1024:
            raise AssertionError("test client sent oversized headers")
    return bytes(request)


def _json_handler(value: object, *, status: int = 200, extra_headers: bytes = b"") -> RequestHandler:
    body = json.dumps(value, separators=(",", ":")).encode("utf-8")

    def handle(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(
            f"HTTP/1.1 {status} Test\r\n".encode("ascii")
            + b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + extra_headers
            + b"Connection: close\r\n\r\n"
            + body
        )

    return handle


def _raw_handler(response: bytes) -> RequestHandler:
    def handle(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(response)

    return handle


def _status_handler(peer_id: str = "4", *, state: str = "Running") -> RequestHandler:
    return _json_handler(
        {
            "BackendState": state,
            "Self": {
                "ID": peer_id,
                "TailscaleIPs": ["100.96.0.4", "fd7a:115c:a1e0::4"],
                # These values must never be returned by the status dataclass.
                "PublicKey": "nodekey:self-secret",
                "MachineKey": "machinekey:self-secret",
            },
            "Peer": {"unexpected": {"ID": "999"}},
        }
    )


def _whois_handler(
    peer_id: object = 2,
    *,
    stable_id: object = "2",
    addresses: list[str] | None = None,
) -> RequestHandler:
    return _json_handler(
        {
            "Node": {
                "ID": peer_id,
                "StableID": stable_id,
                "Addresses": addresses or ["100.96.0.2/32", "fd7a:115c:a1e0::2/128"],
                "Key": "nodekey:peer-secret",
                "Machine": "mkey:peer-secret",
            }
        }
    )


class FakeLocalAPIServer:
    def __init__(self, path: Path, handlers: list[RequestHandler]) -> None:
        self.path = path
        self.handlers = deque(handlers)
        self.requests: list[bytes] = []
        self.errors: list[BaseException] = []
        self._lock = threading.Lock()
        self._connection_threads: list[threading.Thread] = []
        self._stopping = threading.Event()
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._socket.bind(str(path))
        self._socket.listen(16)
        self._socket.settimeout(0.1)
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> "FakeLocalAPIServer":
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                connection, _ = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            thread = threading.Thread(
                target=self._handle_connection,
                args=(connection,),
                daemon=True,
            )
            self._connection_threads.append(thread)
            thread.start()

    def _handle_connection(self, connection: socket.socket) -> None:
        try:
            request = _read_request(connection)
            # The wake-up connection used by close(), and a connection
            # rejected after SO_PEERCRED but before HTTP, send no request.
            if not request:
                return
            with self._lock:
                self.requests.append(request)
                if not self.handlers:
                    raise AssertionError("unexpected LocalAPI request")
                handler = self.handlers.popleft()
            handler(connection, request)
        except BaseException as exc:  # pragma: no cover - surfaced in close
            with self._lock:
                self.errors.append(exc)
        finally:
            connection.close()

    def close(self) -> None:
        self._stopping.set()
        try:
            wake = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            wake.connect(str(self.path))
            wake.close()
        except OSError:
            pass
        self._thread.join(timeout=2)
        self._socket.close()
        for thread in self._connection_threads:
            thread.join(timeout=2)
            if thread.is_alive():
                raise AssertionError("LocalAPI test connection did not stop")
        if self.errors:
            raise self.errors[0]
        if self.handlers:
            raise AssertionError(f"{len(self.handlers)} expected LocalAPI request(s) were not received")

    def __exit__(self, exc_type, exc_value, traceback) -> None:  # noqa: ANN001
        # Do not mask the client's assertion with a secondary unconsumed-script
        # assertion. The successful path still verifies the complete script.
        if exc_type is None:
            self.close()
            return
        self.handlers.clear()
        self.close()


def _error_code(error: pytest.ExceptionInfo[localapi.TailscaleLocalAPIError]) -> str:
    assert error.value.error_code == error.value.code
    return error.value.code


def test_status_uses_bounded_peerless_endpoint_and_returns_no_raw_secrets(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(socket_path, [_status_handler()]) as server:
        result = localapi.TailscaleLocalAPI(socket_path, timeout=1).status(
            expected_self_peer_id="4"
        )

    assert result == localapi.TailscaleLocalStatus(
        backend_state="Running",
        self_peer_id="4",
        addresses=("100.96.0.4", "fd7a:115c:a1e0::4"),
    )
    assert server.requests[0].startswith(b"GET /localapi/v0/status?peers=false HTTP/1.1\r\n")
    assert b"Proxy-Authorization" not in server.requests[0]
    assert "secret" not in repr(result)


@pytest.mark.parametrize(
    ("handler", "expected_code"),
    [
        (_status_handler("5"), "self_identity_mismatch"),
        (_status_handler(state="NeedsLogin"), "backend_not_running"),
        (_json_handler({"BackendState": "Running", "Self": {"ID": "nodekey:not-headscale"}}), "peer_identity_invalid"),
    ],
)
def test_status_fails_closed_for_wrong_or_unusable_self_identity(
    tmp_path: Path,
    handler: RequestHandler,
    expected_code: str,
) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(socket_path, [handler]):
        with pytest.raises(localapi.TailscaleLocalAPIError) as error:
            localapi.TailscaleLocalAPI(socket_path).status(expected_self_peer_id="4")
    assert _error_code(error) == expected_code


def test_whois_requires_exact_headscale_id_stable_id_and_host_address(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    handlers = [
        _whois_handler(),
        _whois_handler(peer_id=3, stable_id="3"),
        _whois_handler(stable_id="n-tailscale-stable-id"),
        _whois_handler(addresses=["100.96.0.0/24"]),
    ]
    with FakeLocalAPIServer(socket_path, handlers):
        client = localapi.TailscaleLocalAPI(socket_path)
        assert client.whois("100.96.0.2", expected_peer_id="2") == localapi.TailscalePeerIdentity(
            peer_id="2",
            address="100.96.0.2",
        )
        with pytest.raises(localapi.TailscaleLocalAPIError) as mismatch:
            client.whois("100.96.0.2", expected_peer_id="2")
        with pytest.raises(localapi.TailscaleLocalAPIError) as not_headscale:
            client.whois("100.96.0.2", expected_peer_id="2")
        with pytest.raises(localapi.TailscaleLocalAPIError) as routed_subnet:
            client.whois("100.96.0.2", expected_peer_id="2")

    assert _error_code(mismatch) == "peer_identity_mismatch"
    assert _error_code(not_headscale) == "peer_not_headscale"
    assert _error_code(routed_subnet) == "peer_address_mismatch"


def test_ipv6_whois_query_is_canonical_and_bounded(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(socket_path, [_whois_handler()]) as server:
        result = localapi.TailscaleLocalAPI(socket_path).whois(
            "fd7a:115c:a1e0::2",
            expected_peer_id="2",
        )
    assert result.address == "fd7a:115c:a1e0::2"
    assert server.requests[0].startswith(
        b"GET /localapi/v0/whois?addr=%5Bfd7a%3A115c%3Aa1e0%3A%3A2%5D%3A0 HTTP/1.1\r\n"
    )


def test_dial_peer_returns_only_the_upgraded_stream_and_preserves_buffered_bytes(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"

    def upgrade(connection: socket.socket, _request: bytes) -> None:
        # The prefix after the headers deliberately arrives in the same write;
        # it must remain readable through TailscaleDialStream.
        connection.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Connection: upgrade\r\n"
            b"Upgrade: ts-dial\r\n\r\n"
            b"ready:"
        )
        assert connection.recv(4) == b"ping"
        connection.sendall(b"pong")

    with FakeLocalAPIServer(
        socket_path,
        [_status_handler(), _whois_handler(), upgrade, _whois_handler()],
    ) as server:
        client = localapi.TailscaleLocalAPI(socket_path, timeout=1)
        with client.dial_peer(
            "100.96.0.2",
            18080,
            expected_peer_id="2",
            expected_self_peer_id="4",
        ) as stream:
            assert stream.peer_id == "2"
            assert stream.peer_address == "100.96.0.2"
            assert stream.identity_verification == "pre_and_post_dial"
            assert stream.recv(6) == b"ready:"
            stream.sendall(b"ping")
            assert stream.recv(4) == b"pong"
        assert stream.closed

    dial_request = server.requests[2]
    assert dial_request.startswith(b"POST /localapi/v0/dial HTTP/1.1\r\n")
    for exact_header in (
        b"Connection: upgrade\r\n",
        b"Upgrade: ts-dial\r\n",
        b"Dial-Host: 100.96.0.2\r\n",
        b"Dial-Port: 18080\r\n",
        b"Dial-Network: tcp\r\n",
    ):
        assert exact_header in dial_request
    assert b"http_proxy" not in dial_request.lower()
    assert server.requests[3].startswith(b"GET /localapi/v0/whois?")


@pytest.mark.parametrize(
    ("dial_response", "expected_code"),
    [
        (
            b"HTTP/1.1 200 OK\r\nDial-Self: true\r\n"
            b"Dial-Addr: 127.0.0.1:9\r\nContent-Length: 0\r\n\r\n",
            "dial_self_rejected",
        ),
        (
            b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:9/stolen\r\n"
            b"Content-Length: 0\r\n\r\n",
            "localapi_redirect_rejected",
        ),
        (
            b"HTTP/1.1 101 Switching Protocols\r\nConnection: upgrade\r\n"
            b"Upgrade: websocket\r\n\r\n",
            "dial_upgrade_invalid",
        ),
        (
            b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n",
            "dial_rejected",
        ),
    ],
)
def test_dial_never_follows_redirect_or_dial_self_and_requires_exact_upgrade(
    tmp_path: Path,
    dial_response: bytes,
    expected_code: str,
) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(
        socket_path,
        [_status_handler(), _whois_handler(), _raw_handler(dial_response)],
    ):
        with pytest.raises(localapi.TailscaleLocalAPIError) as error:
            localapi.TailscaleLocalAPI(socket_path).dial_peer(
                "100.96.0.2",
                18080,
                expected_peer_id="2",
                expected_self_peer_id="4",
            )
    assert _error_code(error) == expected_code


def test_identity_failure_happens_before_any_dial_request(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(
        socket_path,
        [_status_handler(), _whois_handler(peer_id=99, stable_id="99")],
    ) as server:
        with pytest.raises(localapi.TailscaleLocalAPIError) as error:
            localapi.TailscaleLocalAPI(socket_path).dial_peer(
                "100.96.0.2",
                18080,
                expected_peer_id="2",
                expected_self_peer_id="4",
            )
    assert _error_code(error) == "peer_identity_mismatch"
    assert len(server.requests) == 2
    assert all(b"/localapi/v0/dial " not in request for request in server.requests)


def test_post_dial_whois_mismatch_closes_stream_before_it_is_returned(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    upgrade = _raw_handler(
        b"HTTP/1.1 101 Switching Protocols\r\n"
        b"Connection: upgrade\r\n"
        b"Upgrade: ts-dial\r\n\r\n"
    )
    with FakeLocalAPIServer(
        socket_path,
        [
            _status_handler(),
            _whois_handler(),
            upgrade,
            _whois_handler(peer_id=3, stable_id="3", addresses=["100.96.0.2/32"]),
        ],
    ) as server:
        with pytest.raises(localapi.TailscaleLocalAPIError) as error:
            localapi.TailscaleLocalAPI(socket_path).dial_peer(
                "100.96.0.2",
                18080,
                expected_peer_id="2",
                expected_self_peer_id="4",
            )
    assert _error_code(error) == "peer_identity_mismatch"
    assert len(server.requests) == 4
    assert server.requests[2].startswith(b"POST /localapi/v0/dial HTTP/1.1")
    assert server.requests[3].startswith(b"GET /localapi/v0/whois?")


def test_json_response_bounds_duplicates_redirects_and_timeout_are_fail_closed(tmp_path: Path) -> None:
    socket_path = tmp_path / "tailscaled.sock"

    def timeout_handler(_connection: socket.socket, _request: bytes) -> None:
        time.sleep(0.2)

    oversized_body = b"{" + b'"padding":"' + b"x" * 2000 + b'"}'
    duplicate_body = b'{"BackendState":"Running","BackendState":"Stopped","Self":{"ID":"4"}}'
    handlers = [
        _raw_handler(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(oversized_body)}\r\n\r\n".encode("ascii")
            + oversized_body
        ),
        _raw_handler(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(duplicate_body)}\r\n\r\n".encode("ascii")
            + duplicate_body
        ),
        _raw_handler(
            b"HTTP/1.1 307 Temporary Redirect\r\n"
            b"Location: http://127.0.0.1:9/stolen\r\nContent-Length: 0\r\n\r\n"
        ),
        timeout_handler,
    ]
    with FakeLocalAPIServer(socket_path, handlers):
        bounded = localapi.TailscaleLocalAPI(socket_path, max_json_bytes=1024)
        with pytest.raises(localapi.TailscaleLocalAPIError) as too_large:
            bounded.status(expected_self_peer_id="4")
        with pytest.raises(localapi.TailscaleLocalAPIError) as duplicate:
            localapi.TailscaleLocalAPI(socket_path).status(expected_self_peer_id="4")
        with pytest.raises(localapi.TailscaleLocalAPIError) as redirect:
            localapi.TailscaleLocalAPI(socket_path).status(expected_self_peer_id="4")
        with pytest.raises(localapi.TailscaleLocalAPIError) as timeout:
            localapi.TailscaleLocalAPI(socket_path, timeout=0.05).status(
                expected_self_peer_id="4"
            )

    assert _error_code(too_large) == "localapi_response_too_large"
    assert _error_code(duplicate) == "localapi_json_invalid"
    assert _error_code(redirect) == "localapi_redirect_rejected"
    assert _error_code(timeout) == "localapi_timeout"


def test_socket_path_type_owner_peer_and_permission_have_stable_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    regular_file = tmp_path / "not-a-socket"
    regular_file.write_text("not a socket", encoding="utf-8")
    with pytest.raises(localapi.TailscaleLocalAPIError) as wrong_type:
        localapi.TailscaleLocalAPI(regular_file).discover_socket_path()
    assert _error_code(wrong_type) == "socket_type_invalid"

    symlink = tmp_path / "tailscaled-link.sock"
    symlink.symlink_to(regular_file)
    with pytest.raises(localapi.TailscaleLocalAPIError) as symlink_error:
        localapi.TailscaleLocalAPI(symlink).discover_socket_path()
    assert _error_code(symlink_error) == "socket_type_invalid"

    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(socket_path, []) as server:
        if os.geteuid() == 0:
            os.chown(socket_path, 65534, -1)
            with pytest.raises(localapi.TailscaleLocalAPIError) as owner:
                localapi.TailscaleLocalAPI(socket_path).discover_socket_path()
            assert _error_code(owner) == "socket_owner_untrusted"
            os.chown(socket_path, 0, -1)

        original_connect = socket.socket.connect

        def deny_connect(self: socket.socket, _path: str) -> None:
            raise PermissionError(errno_value, "denied")

        errno_value = 13
        monkeypatch.setattr(socket.socket, "connect", deny_connect)
        with pytest.raises(localapi.TailscaleLocalAPIError) as permission:
            localapi.TailscaleLocalAPI(socket_path).status(expected_self_peer_id="4")
        assert _error_code(permission) == "socket_permission_denied"
        monkeypatch.setattr(socket.socket, "connect", original_connect)
        server.handlers.clear()


def test_untrusted_unix_peer_is_rejected_before_http_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    socket_path = tmp_path / "tailscaled.sock"
    with FakeLocalAPIServer(socket_path, []) as server:
        def reject_peer(_connection: socket.socket) -> None:
            raise localapi.TailscaleLocalAPIError(
                "socket_peer_untrusted",
                "LocalAPI server process is not trusted",
            )

        monkeypatch.setattr(
            localapi.TailscaleLocalAPIClient,
            "_verify_peer_credentials",
            staticmethod(reject_peer),
        )
        with pytest.raises(localapi.TailscaleLocalAPIError) as error:
            localapi.TailscaleLocalAPI(socket_path).status(expected_self_peer_id="4")
        assert _error_code(error) == "socket_peer_untrusted"
        server.handlers.clear()
    assert server.requests == []


@pytest.mark.parametrize(
    "path",
    [
        "relative/tailscaled.sock",
        "/tmp/../tmp/tailscaled.sock",
        "/tmp/tailscaled.sock\nignored",
        "/" + "x" * 108,
    ],
)
def test_socket_path_boundary_rejects_ambiguous_or_injectable_paths(path: str) -> None:
    with pytest.raises(localapi.TailscaleLocalAPIError) as error:
        localapi.TailscaleLocalAPI(path).discover_socket_path()
    assert _error_code(error) == "socket_path_invalid"


@pytest.mark.parametrize(
    ("address", "port", "peer_id", "self_id", "expected_code"),
    [
        ("provider.example", 18080, "2", "4", "target_address_invalid"),
        ("127.0.0.1", 18080, "2", "4", "target_address_invalid"),
        ("100.96.0.2\r\nDial-Port: 22", 18080, "2", "4", "target_address_invalid"),
        ("100.96.0.2", 0, "2", "4", "target_port_invalid"),
        ("100.96.0.2", 18080, "nodekey:peer", "4", "expected_peer_id_invalid"),
        ("100.96.0.2", 18080, "2", "2", "dial_self_rejected"),
    ],
)
def test_dial_arguments_cannot_escape_identity_or_request_boundaries(
    tmp_path: Path,
    address: str,
    port: int,
    peer_id: str,
    self_id: str,
    expected_code: str,
) -> None:
    missing_socket = tmp_path / "does-not-matter.sock"
    with pytest.raises(localapi.TailscaleLocalAPIError) as error:
        localapi.TailscaleLocalAPI(missing_socket).dial_peer(
            address,
            port,
            expected_peer_id=peer_id,
            expected_self_peer_id=self_id,
        )
    assert _error_code(error) == expected_code
