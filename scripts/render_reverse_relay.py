"""Render SafeLine origin and per-Provider OpenSSH configuration from a local roster."""
from __future__ import annotations

import argparse
import base64
import binascii
import ipaddress
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "control-plane"))

from app.agent.data_endpoint_policy import reverse_relay_base
from app.agent.provider_reverse import RELAY_USER

TEMPLATES = REPO / "deploy" / "data-path"


def trusted_ipv4(value: str) -> str:
    addr = ipaddress.IPv4Address(value)
    allowed_networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
    if not any(addr in ipaddress.IPv4Network(network) for network in allowed_networks):
        raise ValueError("SafeLine origin and connector must use a private IPv4 link")
    return str(addr)


def unadorned_ed25519_key(value: str) -> str:
    fields = value.strip().split()
    if len(fields) != 2 or fields[0] != "ssh-ed25519":
        raise ValueError("Expected an unadorned ssh-ed25519 public key")
    try:
        raw = base64.b64decode(fields[1], validate=True)
    except binascii.Error:
        raise ValueError("Invalid SSH public key encoding") from None
    if len(raw) != 51 or not raw.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"):
        raise ValueError("Expected a valid Ed25519 SSH public key")
    return fields[1]


def render(config: dict) -> dict[str, str]:
    origin = config["origin"]
    reverse_relay_base(origin, "validate")
    hostname = origin.removeprefix("https://")
    listen = trusted_ipv4(config["origin_ip"])
    safeline = trusted_ipv4(config["safeline_ip"])
    origin_port = config["origin_port"]
    if type(origin_port) is not int or not 1024 <= origin_port <= 65535:
        raise ValueError("Invalid origin listener port")
    nodes = config["nodes"]
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("Supply at least one provisioned Provider")

    sshd_template = (TEMPLATES / "sshd-match.conf.template").read_text(encoding="utf-8")
    keys_template = (TEMPLATES / "authorized_keys.example").read_text(encoding="utf-8")
    keys_line = next(line for line in keys_template.splitlines() if line.startswith("restrict,"))
    files = {}
    sshd = []
    routes = []
    seen_ids, seen_users, seen_ports, seen_keys = set(), set(), {origin_port}, set()
    for node in nodes:
        node_id, user, port = node["node_id"], node["ssh_user"], node["remote_port"]
        reverse_relay_base(origin, node_id)
        if not RELAY_USER.fullmatch(user):
            raise ValueError("Reverse Provider needs a dedicated fog-r-* SSH user")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid Provider listener port")
        key = unadorned_ed25519_key(node["public_key"])
        if node_id in seen_ids or user in seen_users or port in seen_ports or key in seen_keys:
            raise ValueError("Each reverse Provider needs a distinct ID, SSH user, port and key")
        seen_ids.add(node_id)
        seen_users.add(user)
        seen_ports.add(port)
        seen_keys.add(key)
        sshd.append(sshd_template.replace("__RELAY_FORWARD_USER__", user)
                    .replace("__REMOTE_FORWARD_PORT__", str(port)))
        files[f"authorized_keys/{user}"] = (
            keys_line.replace("__REMOTE_FORWARD_PORT__", str(port))
            .replace("__PROVIDER_TO_RELAY_PUBLIC_KEY__", key)
            .replace("__RELAY_NAME__", node_id) + "\n"
        )
        endpoint = f"http://127.0.0.1:{port}/agent"
        path = f"/r/{node_id}/agent"
        routes.append(f"""    location = {path}/health {{
        limit_except GET {{ deny all; }}
        proxy_pass {endpoint}/health;
    }}
    location ^~ {path}/files/ {{
        limit_except GET {{ deny all; }}
        proxy_pass {endpoint}/files/;
    }}
""")
        if node.get("allow_upload") is True:
            routes.append(f"""    location ^~ {path}/uploads/ {{
        limit_except GET PUT POST DELETE {{ deny all; }}
        proxy_pass {endpoint}/uploads/;
    }}
""")

    # Reset Match before returning to other sshd snippets.
    files["sshd-fognas-reverse.conf"] = "\nMatch all\n".join(sshd) + "\nMatch all\n"
    files["nginx-fognas-reverse.conf"] = f"""# Origin for the SafeLine HTTPS site. Restrict network ingress to SafeLine.
server {{
    listen {listen}:{origin_port} default_server;
    server_name {hostname};
    if ($http_host != "{hostname}") {{ return 421; }}
    allow {safeline};
    deny all;
    access_log off;

    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host 127.0.0.1;
    proxy_set_header Cookie "";
    proxy_set_header Accept-Encoding "";
    proxy_set_header Authorization $http_authorization;
    proxy_set_header Range $http_range;
    proxy_pass_header Content-Range;
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_redirect off;
    proxy_connect_timeout 3s;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    client_body_timeout 60s;
    client_max_body_size 64m;
    gzip off;
    add_header Cache-Control "no-store" always;
    add_header X-Content-Type-Options "nosniff" always;

{"".join(routes)}    location / {{ return 404; }}
}}
"""
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roster", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    files = render(json.loads(args.roster.read_text(encoding="utf-8-sig")))
    args.output.mkdir(parents=True, exist_ok=False)
    for name, value in files.items():
        target = args.output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
