"""HTTP/1.1 persistent connections between direct-HTTPS consumers and Providers."""
from __future__ import annotations

import hashlib
import ipaddress
import os
import socket
import ssl
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.agent import consumer_downloader, provider_server
from app.agent.consumer_downloader import (
    INITIAL_ADAPTIVE_RANGE_BYTES,
    INITIAL_HTTPS_ADAPTIVE_RANGE_BYTES,
    Chunk,
    EndpointCandidate,
    Provider,
    _download_range,
    _open_candidate_request,
    close_idle_provider_connections,
)
from app.agent.provider_server import BoundedThreadingHTTPServer, FileCatalog, build_handler

TOKEN = "static-keepalive-token"


class _CountingServer(BoundedThreadingHTTPServer):
    def __init__(self, *args, **kwargs) -> None:
        self.accepted = 0
        super().__init__(*args, **kwargs)

    def get_request(self):
        request = super().get_request()
        self.accepted += 1
        return request


def _ip_cert(root: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = root / "keepalive-ca.pem"
    key_path = root / "keepalive-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture
def provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A static-token loopback Provider; optionally TLS-wrapped like stunnel."""
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    data = os.urandom(3 * 1024 * 1024 + 17)
    source = tmp_path / "shared"
    source.mkdir()
    (source / "payload.bin").write_bytes(data)
    catalog = FileCatalog(source)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]
    started: list[tuple[_CountingServer, threading.Thread]] = []

    def start(*, tls: bool, handler_timeout: float | None = None):
        handler = build_handler(catalog, token=TOKEN)
        if handler_timeout is not None:
            handler = type("TimedHandler", (handler,), {"timeout": handler_timeout})
        server = _CountingServer(("127.0.0.1", 0), handler)
        ca_path = None
        if tls:
            ca_path, key_path = _ip_cert(tmp_path)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(ca_path, key_path)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        started.append((server, thread))
        return server, ca_path

    yield data, content_hash, start
    close_idle_provider_connections()
    for server, thread in started:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _raw_get(path: str, *, byte_range: str | None = None, extra: str = "") -> bytes:
    lines = [f"GET {path} HTTP/1.1", "Host: 127.0.0.1", f"Authorization: Bearer {TOKEN}"]
    if byte_range:
        lines.append(f"Range: bytes={byte_range}")
    return ("\r\n".join(lines) + "\r\n" + extra + "\r\n").encode("ascii")


def _read_response(sock_file) -> tuple[str, dict[str, str], bytes]:
    status = sock_file.readline().decode("ascii").strip()
    headers: dict[str, str] = {}
    while True:
        line = sock_file.readline().decode("latin-1")
        if line in {"\r\n", "\n", ""}:
            break
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    body = sock_file.read(int(headers.get("content-length", "0")))
    return status, headers, body


def test_provider_serves_sequential_ranges_on_one_connection(provider) -> None:
    data, content_hash, start = provider
    server, _ = start(tls=False)
    path = f"/agent/files/{content_hash}"
    with socket.create_connection(server.server_address, timeout=5) as sock:
        reader = sock.makefile("rb")
        for first, last in ((0, 1023), (1024, 4095), (len(data) - 10, len(data) - 1)):
            sock.sendall(_raw_get(path, byte_range=f"{first}-{last}"))
            status, headers, body = _read_response(reader)
            assert status == "HTTP/1.1 206 Partial Content"
            assert headers.get("connection") != "close"
            assert body == data[first : last + 1]
    assert server.accepted == 1


def test_provider_rejects_request_body_and_closes(provider) -> None:
    _data, content_hash, start = provider
    server, _ = start(tls=False)
    with socket.create_connection(server.server_address, timeout=5) as sock:
        reader = sock.makefile("rb")
        sock.sendall(
            _raw_get(f"/agent/files/{content_hash}", extra="Content-Length: 4\r\n") + b"GET "
        )
        status, headers, _body = _read_response(reader)
        assert status.startswith("HTTP/1.1 400")
        assert headers.get("connection") == "close"
        assert reader.read() == b""


def test_provider_unsatisfiable_range_is_framed_and_closes(provider) -> None:
    data, content_hash, start = provider
    server, _ = start(tls=False)
    with socket.create_connection(server.server_address, timeout=5) as sock:
        reader = sock.makefile("rb")
        sock.sendall(
            _raw_get(f"/agent/files/{content_hash}", byte_range=f"{len(data)}-{len(data) + 5}")
        )
        status, headers, body = _read_response(reader)
        assert status.startswith("HTTP/1.1 416")
        assert headers.get("connection") == "close"
        assert int(headers["content-length"]) == len(body)
        assert reader.read() == b""


def test_provider_announces_close_at_keepalive_request_cap(provider, monkeypatch) -> None:
    data, content_hash, start = provider
    monkeypatch.setattr(provider_server, "MAX_KEEPALIVE_REQUESTS", 2)
    server, _ = start(tls=False)
    with socket.create_connection(server.server_address, timeout=5) as sock:
        reader = sock.makefile("rb")
        sock.sendall(_raw_get(f"/agent/files/{content_hash}", byte_range="0-9"))
        assert _read_response(reader)[1].get("connection") != "close"
        sock.sendall(_raw_get(f"/agent/files/{content_hash}", byte_range="10-19"))
        status, headers, body = _read_response(reader)
        assert status.startswith("HTTP/1.1 206")
        assert headers.get("connection") == "close"
        assert body == data[10:20]
        assert reader.read() == b""


def _https_candidate(server) -> EndpointCandidate:
    return EndpointCandidate(
        url=f"https://127.0.0.1:{server.server_address[1]}/agent/files/",
        path_type="public",
        transport_security="tls",
        candidate_index=0,
        transport_mode="https",
    )


def _range_get(candidate, content_hash, first, last, ca_path):
    target = EndpointCandidate(
        url=candidate.url + content_hash,
        path_type=candidate.path_type,
        transport_security=candidate.transport_security,
        candidate_index=candidate.candidate_index,
        transport_mode=candidate.transport_mode,
    )
    with _open_candidate_request(
        target,
        method="GET",
        headers={"Accept-Encoding": "identity", "Range": f"bytes={first}-{last}"},
        token=TOKEN,
        timeout=5,
        ca_file=str(ca_path),
    ) as response:
        assert response.status == 206
        body = response.read(last - first + 1)
        assert response.read(1) == b""
        return body, response.transport_evidence


def test_consumer_reuses_one_tls_connection_for_sequential_ranges(provider) -> None:
    data, content_hash, start = provider
    server, ca_path = start(tls=True)
    candidate = _https_candidate(server)
    evidence = []
    for first in range(0, 4 * 65536, 65536):
        body, item = _range_get(candidate, content_hash, first, first + 65535, ca_path)
        assert body == data[first : first + 65536]
        evidence.append(item["connection_reused"])
    assert evidence == [False, True, True, True]
    assert server.accepted == 1


def test_consumer_retries_once_when_pooled_connection_was_closed(provider) -> None:
    data, content_hash, start = provider
    server, ca_path = start(tls=True, handler_timeout=0.2)
    candidate = _https_candidate(server)
    _range_get(candidate, content_hash, 0, 99, ca_path)
    time.sleep(0.6)  # the Provider drops the idle socket; the pool still holds it
    body, evidence = _range_get(candidate, content_hash, 100, 199, ca_path)
    assert body == data[100:200]
    assert evidence["connection_reused"] is False
    assert server.accepted == 2


def test_consumer_error_status_raises_http_error_and_is_not_pooled(provider) -> None:
    _data, content_hash, start = provider
    server, ca_path = start(tls=True)
    candidate = _https_candidate(server)
    target = EndpointCandidate(
        url=candidate.url + content_hash,
        path_type="public",
        transport_security="tls",
        candidate_index=0,
        transport_mode="https",
    )
    with pytest.raises(urllib.error.HTTPError) as raised:
        _open_candidate_request(
            target,
            method="GET",
            headers={"Accept-Encoding": "identity"},
            token="wrong-token",
            timeout=5,
            ca_file=str(ca_path),
        )
    assert raised.value.code == 401
    _range_get(candidate, content_hash, 0, 9, ca_path)
    assert server.accepted == 2


def test_consumer_keepalive_can_be_disabled(provider, monkeypatch) -> None:
    _data, content_hash, start = provider
    server, ca_path = start(tls=True)
    monkeypatch.setenv("VPSAGG_PROVIDER_HTTPS_KEEPALIVE", "0")
    candidate = _https_candidate(server)
    for first in (0, 10):
        _body, evidence = _range_get(candidate, content_hash, first, first + 9, ca_path)
        assert "connection_reused" not in evidence
    assert server.accepted == 2


def test_head_probe_connection_is_reused_by_following_get(provider) -> None:
    data, content_hash, start = provider
    server, ca_path = start(tls=True)
    candidate = _https_candidate(server)
    target = EndpointCandidate(
        url=candidate.url + content_hash,
        path_type="public",
        transport_security="tls",
        candidate_index=0,
        transport_mode="https",
    )
    with _open_candidate_request(
        target,
        method="HEAD",
        headers={"Accept-Encoding": "identity", "Range": "bytes=0-9"},
        token=TOKEN,
        timeout=5,
        ca_file=str(ca_path),
    ) as response:
        assert response.status == 206
    body, evidence = _range_get(candidate, content_hash, 0, 9, ca_path)
    assert body == data[:10]
    assert evidence["connection_reused"] is True
    assert server.accepted == 1


@pytest.mark.parametrize(
    ("transport_mode", "url", "expected"),
    [
        ("https", "https://provider.example/file", INITIAL_HTTPS_ADAPTIVE_RANGE_BYTES),
        ("loopback", "http://127.0.0.1:1/file", INITIAL_ADAPTIVE_RANGE_BYTES),
    ],
)
def test_adaptive_range_initial_segment_depends_on_transport(transport_mode, url, expected) -> None:
    data = os.urandom(INITIAL_HTTPS_ADAPTIVE_RANGE_BYTES * 2)
    provider = Provider(
        provider_id="provider-a",
        endpoint_candidates=(
            EndpointCandidate(
                url=url,
                path_type="public",
                transport_security="tls" if transport_mode == "https" else "loopback",
                candidate_index=0,
                transport_mode=transport_mode,
            ),
        ),
    )
    chunk = Chunk(
        chunk_id="initial-size",
        ordinal=0,
        offset=0,
        length=len(data),
        provider_id="provider-a",
        alternate_provider_ids=(),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    lengths: list[int] = []

    def fetch(_provider, *, start, length, **_kwargs):
        lengths.append(length)
        return data[start : start + length], {"transport_mode": transport_mode}, 1.0

    with TemporaryDirectory() as tmp:
        destination = Path(tmp) / "partial"
        descriptor = os.open(
            destination,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0),
            0o600,
        )
        os.ftruncate(descriptor, len(data))
        try:
            with patch.object(consumer_downloader, "_fetch_range_segment", side_effect=fetch):
                received, _evidence = _download_range(
                    provider,
                    chunk,
                    destination_offset=0,
                    fd=descriptor,
                    token=None,
                    plan_id="plan-initial",
                    consumer_id="consumer-a",
                    total_bytes=len(data),
                    timeout=60,
                    token_resolver=lambda _provider_id: "token",
                )
        finally:
            os.close(descriptor)
        assert destination.read_bytes() == data
    assert received == len(data)
    assert lengths[0] == expected
