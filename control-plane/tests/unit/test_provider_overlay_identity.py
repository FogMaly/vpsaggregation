from __future__ import annotations

import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from app.agent.provider_server import (
    TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    FileCatalog,
    build_handler,
    serve,
)
from app.agent.tailscale_localapi import (
    TailscaleLocalAPIError,
    TailscaleLocalStatus,
    TailscalePeerIdentity,
)
from app.agent.transfer_auth import issue_transfer_token


PROVIDER_PEER_ID = "101"
CONSUMER_PEER_ID = "202"
LISTENER_IP = "127.0.0.1"


class FakeLocalAPI:
    def __init__(
        self,
        *,
        runtime_status: TailscaleLocalStatus | Exception | None = None,
        whois_peer_id: str = CONSUMER_PEER_ID,
        whois_address: str = LISTENER_IP,
        self_addresses: tuple[str, ...] = (LISTENER_IP,),
    ) -> None:
        self.startup_status = TailscaleLocalStatus(
            backend_state="Running",
            self_peer_id=PROVIDER_PEER_ID,
            addresses=self_addresses,
        )
        self.runtime_status = runtime_status
        self.whois_peer_id = whois_peer_id
        self.whois_address = whois_address
        self.status_calls: list[str] = []
        self.whois_calls: list[tuple[str, str]] = []

    def status(self, *, expected_self_peer_id: str) -> TailscaleLocalStatus:
        self.status_calls.append(expected_self_peer_id)
        if len(self.status_calls) == 1 or self.runtime_status is None:
            return self.startup_status
        if isinstance(self.runtime_status, Exception):
            raise self.runtime_status
        return self.runtime_status

    def whois(self, address: str, *, expected_peer_id: str) -> TailscalePeerIdentity:
        self.whois_calls.append((address, expected_peer_id))
        return TailscalePeerIdentity(
            peer_id=self.whois_peer_id,
            address=self.whois_address,
        )


def _catalog(tmp_path: Path) -> tuple[FileCatalog, str, bytes]:
    payload = b"identity-bound provider payload"
    (tmp_path / "payload.bin").write_bytes(payload)
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    return catalog, catalog.manifests()[0]["content_hash"], payload


def _transfer_token(
    content_hash: str,
    payload: bytes,
    *,
    provider_peer_id: str = PROVIDER_PEER_ID,
) -> str:
    return issue_transfer_token(
        "node-secret",
        provider_id="provider-a",
        consumer_id="consumer-a",
        content_hash=content_hash,
        plan_id="plan-a",
        overlay_provider="headscale",
        provider_peer_id=provider_peer_id,
        consumer_peer_id=CONSUMER_PEER_ID,
        ttl_seconds=60,
        range_start=0,
        range_length=len(payload),
    )


def _request(url: str, token: str, *, method: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(
        url,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "X-VPSAgg-Plan-ID": "plan-a",
            "X-VPSAgg-Consumer-ID": "consumer-a",
        },
    )


def _start_provider(
    catalog: FileCatalog,
    localapi: FakeLocalAPI,
    *,
    transport_mode: str = "overlay",
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    handler = build_handler(
        catalog,
        node_id="provider-a",
        node_token="node-secret",
        expected_self_peer_id=PROVIDER_PEER_ID,
        localapi_client=localapi,  # type: ignore[arg-type]
        transport_mode=transport_mode,
    )
    server = ThreadingHTTPServer((LISTENER_IP, 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_provider(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_dynamic_provider_requires_canonical_configured_self_identity(tmp_path: Path) -> None:
    catalog, _content_hash, _payload = _catalog(tmp_path)
    for value in (None, "", "node-101", "01", "9223372036854775808"):
        with pytest.raises(ValueError, match="expected_self_peer_id"):
            build_handler(
                catalog,
                node_id="provider-a",
                node_token="node-secret",
                expected_self_peer_id=value,
                localapi_client=FakeLocalAPI(),  # type: ignore[arg-type]
            )


def test_serve_validates_tailscaled_self_and_bind_before_listening(tmp_path: Path) -> None:
    localapi = FakeLocalAPI(self_addresses=("100.64.0.3",))
    with pytest.raises(ValueError, match="listener is not owned"):
        serve(
            tmp_path,
            host="100.64.0.2",
            port=0,
            node_id="provider-a",
            node_token="node-secret",
            expected_self_peer_id=PROVIDER_PEER_ID,
            localapi_client=localapi,  # type: ignore[arg-type]
        )
    assert localapi.status_calls == [PROVIDER_PEER_ID]


def test_token_tls_gateway_is_dynamic_and_loopback_only(tmp_path: Path) -> None:
    localapi = FakeLocalAPI(self_addresses=("100.96.0.6",))
    with pytest.raises(ValueError, match="explicit loopback"):
        serve(
            tmp_path,
            host="100.96.0.6",
            port=0,
            node_id="provider-a",
            node_token="node-secret",
            expected_self_peer_id=PROVIDER_PEER_ID,
            localapi_client=localapi,  # type: ignore[arg-type]
            transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
        )

    catalog, _content_hash, _payload = _catalog(tmp_path)
    with pytest.raises(ValueError, match="dynamic Provider authentication"):
        build_handler(
            catalog,
            token="static-token",
            transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
        )
    with pytest.raises(ValueError, match="explicit LocalAPI client"):
        build_handler(
            catalog,
            node_id="provider-a",
            node_token="node-secret",
            expected_self_peer_id=PROVIDER_PEER_ID,
            transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
        )

    server = serve(
        tmp_path,
        host=LISTENER_IP,
        port=0,
        node_id="provider-a",
        node_token="node-secret",
        expected_self_peer_id=PROVIDER_PEER_ID,
        localapi_client=localapi,  # type: ignore[arg-type]
        transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    )
    server.server_close()
    # serve() and build_handler() both fail closed before opening the listener.
    assert localapi.status_calls == [PROVIDER_PEER_ID, PROVIDER_PEER_ID]


def test_build_handler_fails_startup_when_tailscaled_is_down(tmp_path: Path) -> None:
    catalog, _content_hash, _payload = _catalog(tmp_path)
    localapi = FakeLocalAPI()
    localapi.runtime_status = TailscaleLocalAPIError(
        "backend_not_running",
        "tailscaled backend is not running",
    )
    # Make the first status call fail too: build_handler must not create a
    # dynamic handler that hopes tailscaled will recover on the first request.
    localapi.status_calls.append(PROVIDER_PEER_ID)
    with pytest.raises(TailscaleLocalAPIError):
        build_handler(
            catalog,
            node_id="provider-a",
            node_token="node-secret",
            expected_self_peer_id=PROVIDER_PEER_ID,
            localapi_client=localapi,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("method", ["HEAD", "GET"])
@pytest.mark.parametrize(
    ("failure", "runtime_status", "whois_peer_id", "whois_address", "token_peer_id"),
    [
        ("source-peer", None, "303", LISTENER_IP, PROVIDER_PEER_ID),
        ("source-address", None, CONSUMER_PEER_ID, "127.0.0.2", PROVIDER_PEER_ID),
        (
            "self-mismatch",
            TailscaleLocalStatus(
                backend_state="Running",
                self_peer_id="999",
                addresses=(LISTENER_IP,),
            ),
            CONSUMER_PEER_ID,
            LISTENER_IP,
            PROVIDER_PEER_ID,
        ),
        (
            "tailscaled-down",
            TailscaleLocalAPIError(
                "backend_not_running",
                "tailscaled backend is not running",
            ),
            CONSUMER_PEER_ID,
            LISTENER_IP,
            PROVIDER_PEER_ID,
        ),
        ("token-self-mismatch", None, CONSUMER_PEER_ID, LISTENER_IP, "999"),
    ],
)
def test_dynamic_provider_identity_failures_are_403_before_opening_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    failure: str,
    runtime_status: TailscaleLocalStatus | Exception | None,
    whois_peer_id: str,
    whois_address: str,
    token_peer_id: str,
) -> None:
    del failure
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    catalog, content_hash, payload = _catalog(tmp_path)
    localapi = FakeLocalAPI(
        runtime_status=runtime_status,
        whois_peer_id=whois_peer_id,
        whois_address=whois_address,
    )
    token = _transfer_token(content_hash, payload, provider_peer_id=token_peer_id)
    server, thread = _start_provider(catalog, localapi)
    endpoint = f"http://{LISTENER_IP}:{server.server_address[1]}/agent/files/{content_hash}"
    try:
        with patch("app.agent.provider_server._open_record") as open_record:
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(_request(endpoint, token, method=method), timeout=5)
            assert exc_info.value.code == 403
            open_record.assert_not_called()
    finally:
        _stop_provider(server, thread)


def test_dynamic_provider_rechecks_correct_whois_for_head_and_get(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    catalog, content_hash, payload = _catalog(tmp_path)
    localapi = FakeLocalAPI()
    token = _transfer_token(content_hash, payload)
    server, thread = _start_provider(catalog, localapi)
    endpoint = f"http://{LISTENER_IP}:{server.server_address[1]}/agent/files/{content_hash}"
    try:
        with urllib.request.urlopen(_request(endpoint, token, method="HEAD"), timeout=5) as response:
            assert response.status == 200
            assert response.headers["Content-Length"] == str(len(payload))
            assert response.read() == b""
        with urllib.request.urlopen(_request(endpoint, token), timeout=5) as response:
            assert response.status == 200
            assert response.read() == payload
    finally:
        _stop_provider(server, thread)

    # One startup read plus one fresh read and source whois for each request.
    assert localapi.status_calls == [PROVIDER_PEER_ID] * 3
    assert localapi.whois_calls == [
        (LISTENER_IP, CONSUMER_PEER_ID),
        (LISTENER_IP, CONSUMER_PEER_ID),
    ]


def test_token_tls_gateway_rechecks_self_without_trusting_proxy_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    catalog, content_hash, payload = _catalog(tmp_path)
    localapi = FakeLocalAPI(self_addresses=("100.96.0.6",))
    token = _transfer_token(content_hash, payload)
    server, thread = _start_provider(
        catalog,
        localapi,
        transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    )
    endpoint = f"http://{LISTENER_IP}:{server.server_address[1]}/agent/files/{content_hash}"
    try:
        with urllib.request.urlopen(
            _request(endpoint, token, method="HEAD"), timeout=5
        ) as response:
            assert response.status == 200
            assert response.headers["Content-Length"] == str(len(payload))
        with urllib.request.urlopen(_request(endpoint, token), timeout=5) as response:
            assert response.status == 200
            assert response.read() == payload
    finally:
        _stop_provider(server, thread)

    assert localapi.status_calls == [PROVIDER_PEER_ID] * 3
    assert localapi.whois_calls == []


@pytest.mark.parametrize("method", ["HEAD", "GET"])
def test_token_tls_gateway_fails_when_managed_self_identity_disappears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    catalog, content_hash, payload = _catalog(tmp_path)
    localapi = FakeLocalAPI(
        self_addresses=("100.96.0.6",),
        runtime_status=TailscaleLocalAPIError(
            "backend_not_running",
            "tailscaled backend is not running",
        ),
    )
    token = _transfer_token(content_hash, payload)
    server, thread = _start_provider(
        catalog,
        localapi,
        transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    )
    endpoint = f"http://{LISTENER_IP}:{server.server_address[1]}/agent/files/{content_hash}"
    try:
        with patch("app.agent.provider_server._open_record") as open_record:
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(
                    _request(endpoint, token, method=method), timeout=5
                )
            assert exc_info.value.code == 403
            open_record.assert_not_called()
    finally:
        _stop_provider(server, thread)
    assert localapi.whois_calls == []
