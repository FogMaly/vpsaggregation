from __future__ import annotations

import http.client
import socket
import threading
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from app.agent.provider_server import (
    DEFAULT_MAX_CONCURRENT_REQUESTS,
    DEFAULT_REQUEST_QUEUE_SIZE,
    DEFAULT_SOCKET_TIMEOUT_SECONDS,
    BoundedThreadingHTTPServer,
    serve,
)


class _QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return


def _start(server: BoundedThreadingHTTPServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def _stop(server: BoundedThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_accepted_socket_has_finite_read_and_write_timeout() -> None:
    observed: list[float | None] = []

    class TimeoutHandler(_QuietHandler):
        def do_GET(self) -> None:
            observed.append(self.connection.gettimeout())
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        TimeoutHandler,
        socket_timeout_seconds=2.5,
        max_concurrent_requests=2,
    )
    thread = _start(server)
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{server.server_address[1]}/timeout",
            timeout=5,
        ) as response:
            assert response.status == HTTPStatus.NO_CONTENT
    finally:
        _stop(server, thread)
    assert observed == [2.5]


def test_full_concurrency_closes_connection_without_entering_handler() -> None:
    first_entered = threading.Event()
    release_first = threading.Event()
    entered_paths: list[str] = []

    class BlockingHandler(_QuietHandler):
        def do_GET(self) -> None:
            entered_paths.append(self.path)
            first_entered.set()
            if not release_first.wait(5):
                raise RuntimeError("test did not release the bounded worker")
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        BlockingHandler,
        socket_timeout_seconds=5,
        max_concurrent_requests=1,
    )
    thread = _start(server)
    first = socket.create_connection(server.server_address, timeout=2)
    second: socket.socket | None = None
    try:
        first.sendall(b"GET /first HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        assert first_entered.wait(2)

        second = socket.create_connection(server.server_address, timeout=2)
        try:
            second.sendall(
                b"GET /second HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            )
            overloaded_response = second.recv(1024)
        except (BrokenPipeError, ConnectionResetError):
            overloaded_response = b""
        assert overloaded_response == b""
        assert entered_paths == ["/first"]

        release_first.set()
        assert b"204" in first.recv(1024)
    finally:
        release_first.set()
        first.close()
        if second is not None:
            second.close()
        _stop(server, thread)


def test_handler_exception_releases_concurrency_slot() -> None:
    first_thread_exited = threading.Event()
    calls = 0

    class RaisingThenHealthyHandler(_QuietHandler):
        def do_GET(self) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("intentional handler failure")
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()

    class ObservedServer(BoundedThreadingHTTPServer):
        def process_request_thread(self, request, client_address) -> None:
            try:
                super().process_request_thread(request, client_address)
            finally:
                first_thread_exited.set()

    server = ObservedServer(
        ("127.0.0.1", 0),
        RaisingThenHealthyHandler,
        max_concurrent_requests=1,
    )
    # The expected first Handler exception is intentionally silent.
    server.handle_error = lambda _request, _address: None  # type: ignore[method-assign]
    thread = _start(server)
    endpoint = f"http://127.0.0.1:{server.server_address[1]}/request"
    try:
        with pytest.raises(
            (http.client.RemoteDisconnected, ConnectionResetError, urllib.error.URLError)
        ):
            urllib.request.urlopen(endpoint, timeout=5)
        assert first_thread_exited.wait(2)

        with urllib.request.urlopen(endpoint, timeout=5) as response:
            assert response.status == HTTPStatus.NO_CONTENT
    finally:
        _stop(server, thread)
    assert calls == 2


@pytest.mark.parametrize("value", [0, 0.99, 60.01, True, "10", None])
def test_socket_timeout_range_is_validated_before_binding(value: object) -> None:
    with pytest.raises(ValueError, match="between 1 and 60"):
        BoundedThreadingHTTPServer(
            ("127.0.0.1", 0),
            _QuietHandler,
            socket_timeout_seconds=value,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("value", [0, 257, True, 1.5, "64", None])
def test_concurrency_range_is_validated_before_binding(value: object) -> None:
    with pytest.raises(ValueError, match="between 1 and 256"):
        BoundedThreadingHTTPServer(
            ("127.0.0.1", 0),
            _QuietHandler,
            max_concurrent_requests=value,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    ("timeout", "concurrency"),
    [(1, 1), (60, 256), (2.5, 64)],
)
def test_server_accepts_only_in_range_resource_limits(
    timeout: float,
    concurrency: int,
) -> None:
    server = BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        _QuietHandler,
        socket_timeout_seconds=timeout,
        max_concurrent_requests=concurrency,
    )
    try:
        assert server.socket_timeout_seconds == float(timeout)
        assert server.max_concurrent_requests == concurrency
    finally:
        server.server_close()


def test_serve_and_runtime_callers_inherit_bounded_defaults(tmp_path: Path) -> None:
    server = serve(tmp_path, token="loopback-lab-token", port=0)
    try:
        assert isinstance(server, BoundedThreadingHTTPServer)
        assert server.socket_timeout_seconds == DEFAULT_SOCKET_TIMEOUT_SECONDS
        assert server.max_concurrent_requests == DEFAULT_MAX_CONCURRENT_REQUESTS
        assert server.request_queue_size == DEFAULT_REQUEST_QUEUE_SIZE
        assert server.daemon_threads is True
        assert server.block_on_close is False
    finally:
        server.server_close()


def test_upload_assemble_precomputes_chunk_hashes_without_rehash_and_refresh_preserves_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import os
    import time

    from app.agent import provider_server as ps

    monkeypatch.setenv("VPSAGG_UPLOAD_MIN_FREE_BYTES", "0")
    catalog = ps.FileCatalog(tmp_path)
    staging = ps._ProviderUploadManager(catalog)
    upload_id = "upl_0123456789abcdef0123"
    chunk0 = b"A" * (512 * 1024)
    chunk1 = b"B" * (256 * 1024)
    payload = chunk0 + chunk1
    expected_hash = f"sha256:{hashlib.sha256(payload).hexdigest()}"

    staging.write_chunk(upload_id, 0, chunk0)
    staging.write_chunk(upload_id, 1, chunk1)

    # Assemble must compute catalog chunk hashes inline in a single pass,
    # never invoking hash_stream_with_chunks to re-read the assembled file.
    def _forbid_rehash(*_args, **_kwargs):
        raise AssertionError("register_replica should reuse precomputed chunk_hashes without re-hashing")

    monkeypatch.setattr(ps, "hash_stream_with_chunks", _forbid_rehash)

    result = staging.assemble(
        upload_id,
        content_hash=expected_hash,
        file_name="vacation-4k.mp4",
        size_bytes=len(payload),
        chunk_size=len(chunk0),
        total_chunks=2,
        chunk_sources={},
    )
    assert result["content_hash"] == expected_hash
    assert result["size_bytes"] == len(payload)

    record = catalog.get(expected_hash)
    assert record is not None
    assert record.file_name == "vacation-4k.mp4"
    assert record.size_bytes == len(payload)
    assert record.chunk_size == ps.catalog_chunk_size(len(payload))
    assert len(record.chunk_hashes) == 1
    assert record.chunk_hashes[0] == hashlib.sha256(payload).hexdigest()

    # Create a stale abandoned upload directory (>24h old) to verify refresh() reaps it.
    stale_upload = tmp_path / ".fognas_uploads" / "upl_fedcba98765432109876"
    stale_upload.mkdir(parents=True, exist_ok=True)
    old_ts = time.time() - ps._UPLOAD_SESSION_TTL_SECONDS - 120
    os.utime(stale_upload, (old_ts, old_ts))

    # Restore real hash_stream_with_chunks and verify refresh() keeps the human filename
    # and reaps the expired staging dir.
    monkeypatch.undo()
    catalog.refresh()
    refreshed = catalog.get(expected_hash)
    assert refreshed is not None
    assert refreshed.file_name == "vacation-4k.mp4"
    assert not stale_upload.exists()
