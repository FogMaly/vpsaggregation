from __future__ import annotations

import base64
import hashlib
import http.client
import runpy
from pathlib import Path

import pytest

from app.agent.consumer_downloader import _should_use_public_ca_for_url
from app.agent.data_endpoint_policy import is_reverse_relay_endpoint, reverse_relay_base
from app.agent.provider_reverse import ReverseProvider, _ssh_command
from app.agent.provider_sync import SyncError
from app.agent.transfer_auth import issue_transfer_token
from app.api.routes.desktop import _resolve_routable_provider_base_url
from app.core.config import settings
from app.models.node import NodeORM

ORIGIN = "https://relay.example.com"
NODE = "ext-home-1"
TOKEN = "test-only-provider-signing-secret"


def test_reverse_endpoint_authority(monkeypatch):
    path = f"/r/{NODE}/agent/files/sha256%3Aabcd"
    assert reverse_relay_base(ORIGIN, NODE) == f"{ORIGIN}/r/{NODE}"
    assert is_reverse_relay_endpoint(ORIGIN + path, ORIGIN, NODE)
    assert not is_reverse_relay_endpoint(ORIGIN + path, ORIGIN, "ext-home-2")
    assert not is_reverse_relay_endpoint(ORIGIN + ".example" + path, ORIGIN)
    assert not is_reverse_relay_endpoint(ORIGIN + path + "?next=x", ORIGIN)
    assert not is_reverse_relay_endpoint(ORIGIN + path + "/%2e%2e", ORIGIN)
    assert not is_reverse_relay_endpoint(ORIGIN + path + "/%2fother", ORIGIN)
    assert not is_reverse_relay_endpoint(ORIGIN + path, "")
    monkeypatch.setenv("VPSAGG_REVERSE_RELAY_ORIGIN", ORIGIN)
    assert _should_use_public_ca_for_url(ORIGIN + path)
    assert not _should_use_public_ca_for_url(ORIGIN + "/agent/files/test")
    assert not _should_use_public_ca_for_url("https://other.example.com" + path)

    monkeypatch.setattr(settings.data_plane, "reverse_relay_origin", ORIGIN)
    node = NodeORM(node_id=NODE, ip_address="10.0.0.1", tags="reverse_relay")
    assert _resolve_routable_provider_base_url(node, None) == f"{ORIGIN}/r/{NODE}"
    assert _resolve_routable_provider_base_url(node, ORIGIN + path) == f"{ORIGIN}/r/{NODE}"
    node.tags = "desktop"
    assert _resolve_routable_provider_base_url(node, ORIGIN + path) is None


def test_config_renders_node_specific_ssh_and_origin_routes():
    renderer = Path(__file__).resolve().parents[3] / "scripts" / "render_reverse_relay.py"
    render = runpy.run_path(str(renderer))["render"]
    raw = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))
    config = {
        "origin": ORIGIN,
        "safeline_ip": "172.18.0.4",
        "origin_ip": "172.18.0.1",
        "origin_port": 34180,
        "nodes": [
            {
                "node_id": NODE,
                "ssh_user": "fog-r-home-1",
                "remote_port": 34181,
                "public_key": "ssh-ed25519 " + base64.b64encode(raw).decode(),
            },
        ],
    }
    result = render(config)
    assert 'permitlisten="127.0.0.1:34181"' in result["authorized_keys/fog-r-home-1"]
    assert "MaxSessions 0" in result["sshd-fognas-reverse.conf"]
    assert "AllowTcpForwarding remote" in result["sshd-fognas-reverse.conf"]
    nginx = result["nginx-fognas-reverse.conf"]
    assert f"location ^~ /r/{NODE}/agent/files/" in nginx
    assert "proxy_pass http://127.0.0.1:34181/agent/files/;" in nginx
    assert "allow 172.18.0.4;" in nginx
    assert "deny all;" in nginx
    assert "/uploads/" not in nginx
    config["nodes"][0]["allow_upload"] = True
    assert f"/r/{NODE}/agent/uploads/" in render(config)["nginx-fognas-reverse.conf"]
    config["nodes"].append({**config["nodes"][0], "node_id": "ext-home-2"})
    with pytest.raises(ValueError, match="distinct"):
        render(config)


def test_reverse_runtime_windows_compatible_range_and_generation(tmp_path, monkeypatch):
    from app.agent import provider_reverse

    share = tmp_path / "share"
    share.mkdir()
    data = bytes(range(256)) * 16
    (share / "test.bin").write_bytes(data)
    (tmp_path / "node.token").write_text(TOKEN, encoding="utf-8")
    (tmp_path / "node.token").chmod(0o600)
    for name in ("id_ed25519", "known_hosts"):
        (tmp_path / name).touch()
    config = {
        "node_id": NODE,
        "control_url": "https://v.example.com",
        "relay_origin": ORIGIN,
        "ssh_host": "ssh.example.com",
        "ssh_user": "fog-r-home-1",
        "ssh_port": 22,
        "remote_port": 34181,
    }
    monkeypatch.delenv("VPSAGG_REVERSE_RELAY_ORIGIN", raising=False)
    monkeypatch.setattr(provider_reverse, "request_json", lambda *args, **kwargs: {"node_id": NODE})
    provider = ReverseProvider(config=config, directory=tmp_path, root=share)
    provider.start_http_server()
    port = provider._server.server_address[1]
    assert f"127.0.0.1:34181:127.0.0.1:{port}" in _ssh_command(config, tmp_path, port)

    class LiveTunnel:
        def poll(self):
            return None

    provider.tunnel = LiveTunnel()
    # A port already occupied by an older process with the same node ID fails readiness.
    with pytest.raises(SyncError, match="identity"):
        provider._ensure_reachable()

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/agent/health")
        response = conn.getresponse()
        assert response.status == 200
        assert provider.health_instance.encode() in response.read()

        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        conn.request("GET", f"/agent/files/{digest}", headers={"Range": "bytes=5-25"})
        response = conn.getresponse()
        assert response.status == 401
        response.read()
        signed_token = issue_transfer_token(
            TOKEN, provider_id=NODE, consumer_id="nas", content_hash=digest, plan_id="plan",
            overlay_provider="direct_https", provider_peer_id=NODE, consumer_peer_id="nas",
            range_start=5, range_length=21,
        )
        conn.request("GET", f"/agent/files/{digest}", headers={
            "Authorization": f"Bearer {signed_token}",
            "X-VPSAgg-Plan-ID": "plan",
            "X-VPSAgg-Consumer-ID": "nas",
            "Range": "bytes=5-25",
        })
        response = conn.getresponse()
        assert response.status == 206
        assert response.getheader("Content-Range") == f"bytes 5-25/{len(data)}"
        assert response.read() == data[5:26]
    finally:
        conn.close()
        provider.stop()
