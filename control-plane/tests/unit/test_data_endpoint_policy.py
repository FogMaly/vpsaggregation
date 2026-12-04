from __future__ import annotations

import pytest

from app.agent.data_endpoint_policy import (
    data_endpoint_path_type,
    data_endpoint_transport_security,
    is_loopback_host,
    is_safe_control_endpoint,
    is_overlay_address,
    is_safe_data_endpoint,
    is_safe_provider_bind_host,
)
from app.agent.provider_server import serve


def test_data_endpoint_transport_is_fail_closed() -> None:
    assert is_safe_data_endpoint("https://provider.example/agent/files/sha256:test")
    assert not is_safe_data_endpoint("http://100.96.0.2:18080/agent/files/sha256:test")
    assert not is_safe_data_endpoint("http://[fd7a:115c:a1e0::2]:18080/agent/files/sha256:test")
    assert is_safe_data_endpoint("http://127.0.0.1:18080/agent/files/sha256:test")
    assert not is_safe_data_endpoint(
        "http://127.0.0.1:18080/agent/files/sha256:test",
        allow_loopback=False,
    )
    for endpoint in (
        "http://[::1]:18080/agent/files/sha256:test",
        "https://127.0.0.1/agent/files/sha256:test",
        "https://[::1]/agent/files/sha256:test",
        "https://localhost/agent/files/sha256:test",
    ):
        assert is_safe_data_endpoint(endpoint)
        assert not is_safe_data_endpoint(endpoint, allow_loopback=False)

    assert not is_safe_data_endpoint("http://203.0.113.9:18080/agent/files/sha256:test")
    assert not is_safe_data_endpoint("http://10.0.0.9:18080/agent/files/sha256:test")
    assert not is_safe_data_endpoint("http://provider.mesh.internal:18080/agent/files/sha256:test")
    assert not is_safe_data_endpoint("https://user:secret@provider.example/file")
    assert not is_safe_data_endpoint("https://provider.example/file?token=secret")


def test_overlay_ranges_are_explicit() -> None:
    assert is_overlay_address("100.96.0.2")
    assert is_overlay_address("fd7a:115c:a1e0::2")
    assert not is_overlay_address("10.0.0.2")
    assert not is_overlay_address("203.0.113.2")


def test_control_endpoint_requires_tls_outside_loopback() -> None:
    assert is_safe_control_endpoint("https://control.example/api/transfers?limit=10")
    assert is_safe_control_endpoint("http://127.0.0.2:34011/api/ready")
    assert is_safe_control_endpoint("http://[::1]:34011/api/ready")
    assert not is_safe_control_endpoint("http://control.example/api")
    assert not is_safe_control_endpoint("http://100.96.0.2/api")
    assert not is_safe_control_endpoint("https://user:secret@control.example/api")
    assert not is_safe_control_endpoint("https://control.example/api#fragment")


def test_endpoint_path_type_is_derived_from_url() -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("::1")
    assert is_loopback_host("service.localhost")
    assert data_endpoint_path_type("http://100.96.0.2:18080/file") == "overlay"
    assert data_endpoint_path_type("https://1.1.1.1/file") == "public"
    assert data_endpoint_path_type("https://provider.example/file") == "advertised"
    assert data_endpoint_path_type("https://127.0.0.1/file") == "unknown"
    assert data_endpoint_transport_security("http://100.96.0.2:18080/file") == "unprotected"
    assert data_endpoint_transport_security("https://100.96.0.2/file") == "tls"
    assert data_endpoint_transport_security("https://provider.example/file") == "tls"
    assert data_endpoint_transport_security("http://127.0.0.1/file") == "local"
    assert data_endpoint_transport_security("http://203.0.113.2/file") == "unprotected"


def test_cleartext_provider_bind_is_limited_to_wireguard_or_loopback(tmp_path) -> None:
    assert is_safe_provider_bind_host("127.0.0.1")
    assert is_safe_provider_bind_host("100.96.0.2")
    assert not is_safe_provider_bind_host("0.0.0.0")
    assert not is_safe_provider_bind_host("10.0.0.2")

    with pytest.raises(ValueError, match="loopback or a literal Overlay IP"):
        serve(tmp_path, host="0.0.0.0", port=0, token="local-test-token")
