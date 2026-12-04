"""Run a loopback Provider over a provisioned outbound OpenSSH connection."""
from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from app.agent.data_endpoint_policy import REVERSE_RELAY_HOST, reverse_relay_base
from app.agent.provider_runtime import ProviderSupervisor, _install_signal_handlers
from app.agent.provider_sync import SyncError, request_json

LOG = logging.getLogger("fognas-provider-reverse")
RELAY_USER = re.compile(r"fog-r-[a-z0-9][a-z0-9-]{0,23}")


def _required_file(directory: Path, name: str) -> Path:
    file = directory / name
    if not file.is_file() or file.is_symlink():
        raise ValueError(f"Missing local relay file: {name}")
    return file.absolute()


def _ssh_command(config: dict, directory: Path, local_port: int) -> list[str]:
    host = config["ssh_host"]
    user = config["ssh_user"]
    port = config["ssh_port"]
    remote_port = config["remote_port"]
    if not REVERSE_RELAY_HOST.fullmatch(host) or not RELAY_USER.fullmatch(user):
        raise ValueError("Invalid relay SSH host or dedicated username")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid SSH port")
    if type(remote_port) is not int or not 1024 <= remote_port <= 65535:
        raise ValueError("Invalid relay listener port")
    key = _required_file(directory, "id_ed25519")
    known_hosts = _required_file(directory, "known_hosts")
    if any(character in known_hosts.as_posix() for character in '\"\r\n%$'):
        raise ValueError("Unsupported known_hosts path")
    if os.name == "nt":
        executable = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "ssh.exe"
        if not executable.is_file():
            raise ValueError("Windows OpenSSH Client is required")
        ssh = str(executable)
    else:
        ssh = "ssh"
    return [
        ssh, "-F", "none", "-N", "-T", "-i", str(key), "-p", str(port),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "StrictHostKeyChecking=yes", "-o", f'UserKnownHostsFile="{known_hosts.as_posix()}"',
        "-o", "GlobalKnownHostsFile=none", "-o", "UpdateHostKeys=no",
        "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
        "-R", f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}", f"{user}@{host}",
    ]


class ReverseProvider(ProviderSupervisor):
    def __init__(self, *, config: dict, directory: Path, root: Path) -> None:
        if not root.is_dir() or root.is_symlink():
            raise ValueError("Choose a dedicated existing provider-share directory")
        control_url = config["control_url"]
        if not control_url.startswith("https://"):
            raise ValueError("Reverse Providers require an HTTPS control plane")
        node_id = config["node_id"]
        token_path = _required_file(directory, "node.token")
        if os.name != "nt" and token_path.stat().st_mode & 0o077:
            raise ValueError("node.token must be accessible only to the Provider user")
        node_token = token_path.read_text(encoding="utf-8-sig").strip()
        origin = config["relay_origin"]
        super().__init__(
            root=root,
            control_url=control_url,
            node_id=node_id,
            node_token=node_token,
            endpoint_base=reverse_relay_base(origin, node_id),
            bind_port=0,
            health_instance=secrets.token_hex(16),
        )
        self.config = config
        self.directory = directory
        self.tunnel = None
        self.reported_up = False
        # Peer assembly uses the public CA only for this configured relay origin.
        os.environ["VPSAGG_REVERSE_RELAY_ORIGIN"] = origin
        peer_ca = directory / "provider-ca.pem"
        if peer_ca.is_file():
            os.environ["VPSAGG_PROVIDER_CA_FILE"] = str(peer_ca)

    def start_http_server(self) -> None:
        _ssh_command(self.config, self.directory, 0)
        identity = request_json(
            "GET", f"{self.control_api}/nodes/self", node_token=self.node_token, timeout=10,
        )
        if not isinstance(identity, dict) or identity.get("node_id") != self.node_id:
            raise ValueError("Relay Provider credentials do not match the configured node ID")
        super().start_http_server()

    def _ensure_reachable(self) -> None:
        if self.tunnel is None or self.tunnel.poll() is not None:
            local_port = self._server.server_address[1]
            self.tunnel = subprocess.Popen(
                _ssh_command(self.config, self.directory, local_port),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
            )
        health = request_json("GET", f"{self.endpoint_base}/agent/health", timeout=5)
        if (
            not isinstance(health, dict)
            or health.get("node_id") != self.node_id
            or health.get("instance") != self.health_instance
        ):
            raise SyncError("Relay HTTPS health does not match the local Provider identity")

    def send_data_plane_heartbeat(self, *, reported_up: bool = True) -> dict:
        if not reported_up:
            if not self.reported_up:
                return {}
            response = super().send_data_plane_heartbeat(reported_up=False)
            self.reported_up = False
            return response
        try:
            self._ensure_reachable()
        except (SyncError, OSError):
            if self.reported_up:
                self.send_data_plane_heartbeat(reported_up=False)
            raise
        usage = shutil.disk_usage(self.root)
        request_json(
            "POST",
            f"{self.control_api}/nodes/{self.node_id}/heartbeat",
            {
                "os_name": platform.system(),
                "disk_total_gb": usage.total / 1024**3,
                "disk_used_pct": 100 * usage.used / usage.total,
            },
            node_token=self.node_token,
            timeout=10,
        )
        response = super().send_data_plane_heartbeat(reported_up=True)
        self.reported_up = True
        return response

    def close_tunnel(self) -> None:
        if self.tunnel is None or self.tunnel.poll() is not None:
            return
        self.tunnel.terminate()
        try:
            self.tunnel.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.tunnel.kill()
            self.tunnel.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--stop-on-stdin-eof", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        config = json.loads(args.config.read_text(encoding="utf-8-sig"))
        provider = ReverseProvider(config=config, directory=args.config.parent, root=args.root)
    except (KeyError, TypeError, ValueError, OSError):
        LOG.error("Invalid reverse Provider configuration or credential files")
        return 2
    _install_signal_handlers(provider._stop_event.set)
    if args.stop_on_stdin_eof:
        def watch_parent():
            sys.stdin.buffer.read(1)
            provider._stop_event.set()

        threading.Thread(target=watch_parent, daemon=True).start()
    try:
        return provider.run_forever()
    except (SyncError, KeyError, TypeError, ValueError, OSError) as exc:
        LOG.error("Reverse Provider startup failed (%s)", type(exc).__name__)
        return 1
    finally:
        provider.close_tunnel()


if __name__ == "__main__":
    raise SystemExit(main())
