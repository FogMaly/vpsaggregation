"""Static safety regressions for the optional public-TLS data-path templates."""
from pathlib import Path


TEMPLATE_ROOT = Path(__file__).resolve().parents[3] / "deploy" / "data-path"


def _read(name: str) -> str:
    return (TEMPLATE_ROOT / name).read_text(encoding="utf-8")


def test_nginx_hash_location_regex_is_quoted() -> None:
    config = _read("provider-nginx.conf.template")

    assert 'location ~ "^/agent/files/sha256:[0-9a-f]{64}$" {' in config
    assert "location ~ ^/agent/files/sha256:[0-9a-f]{64}$ {" not in config


def test_relay_template_bounds_connections_before_sni_inspection() -> None:
    config = _read("relay-haproxy.cfg.template")

    track = config.index("tcp-request connection track-sc0 src")
    inspect = config.index("tcp-request inspect-delay")
    assert track < inspect
    assert "store conn_cur,conn_rate(10s)" in config
    assert "sc0_conn_cur gt" in config
    assert "sc0_conn_rate gt" in config
    assert "user haproxy" in config
    assert "group haproxy" in config
    assert (
        "stats socket /run/haproxy/vpsaggregation-data.sock user haproxy "
        "group haproxy mode 660 level user"
    ) in config


def test_reverse_ssh_transport_disables_sessions_and_bounds_connects() -> None:
    client = _read("ssh-client.conf.template")
    server = _read("sshd-match.conf.template")

    assert "ConnectTimeout 10" in client
    assert "ConnectionAttempts 1" in client
    assert "StrictHostKeyChecking yes" in client
    assert "AuthorizedKeysFile /etc/ssh/authorized_keys/%u" in server
    assert "AllowTcpForwarding remote" in server
    assert "AllowStreamLocalForwarding no" in server
    assert "PermitListen 127.0.0.1:__REMOTE_FORWARD_PORT__" in server
    assert "MaxSessions 0" in server


def test_tunnel_service_cannot_read_provider_tls_private_key() -> None:
    unit = _read("vpsaggregation-data-reverse-tunnel@.service")

    assert "InaccessiblePaths=/etc/vpsaggregation/data-path/provider-key.pem" in unit
