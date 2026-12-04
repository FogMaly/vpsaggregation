"""Use locally registered FinalShell SSH profiles with their saved host keys."""

import base64
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hmac
import json
from pathlib import Path
import re
import socket
import subprocess
import time

import paramiko
import socks


PROFILE_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
NAS_PROFILES = {"e8cjmvdyexp1iz1m", "gf0yvqpgm1r4ngh2", "nysawpigaxd0295m"}
NAS_TAILSCALE = "100.120.115.91"


class ConnectionFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    host: str
    port: int
    user: str
    proxy_id: str
    password: str = field(repr=False)


class FinalShell:
    def __init__(self, root: Path, bridge: Path):
        self.root = root.resolve(strict=True)
        self.bridge = bridge.resolve(strict=True)

    @staticmethod
    def json_file(path: Path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def list_profiles(self) -> dict[str, Profile]:
        root = (self.root / "conn").resolve(strict=True)
        profiles = {}
        for path in sorted(root.rglob("*_connect_config.json")):
            if not path.resolve().is_relative_to(root) or path.is_symlink():
                continue
            raw = self.json_file(path)
            identifier = raw.get("id", "")
            if raw.get("conection_type") != 100 or raw.get("delete_time"):
                continue
            if not PROFILE_ID.fullmatch(identifier) or identifier in profiles or path.name != f"{identifier}_connect_config.json":
                raise ConnectionFailure("ambiguous_profile")
            profiles[identifier] = Profile(
                id=identifier, name="".join(c for c in raw.get("name", "") if c.isprintable())[:120],
                host=raw["host"], port=int(raw["port"]), user=raw["user_name"], proxy_id=str(raw.get("proxy_id") or "0"),
                password=raw.get("password", "") if raw.get("authentication_type") == 1 else "",
            )
        return profiles

    def profile(self, profile_id: str) -> Profile:
        match = self.list_profiles().get(profile_id)
        if match is None:
            raise ConnectionFailure("unknown_profile")
        return match

    def host_keys(self, profile: Profile) -> list[dict]:
        keys = self.json_file(self.root / "knownhosts.json")["host_list"]
        endpoint = f"[{profile.host}]:{profile.port}"
        exact = [item for item in keys if item.get("host") == endpoint and item.get("key")]
        if exact or profile.port != 22:
            return exact
        return [item for item in keys if item.get("host") == profile.host and item.get("key")]

    def password(self, profile: Profile) -> str:
        if not profile.password:
            raise ConnectionFailure("unsupported_authentication")
        try:
            result = subprocess.run(
                [str(self.root / "jre/bin/java.exe"), "-cp", f"{self.bridge};{self.root / 'finalshell.jar'}", "CredentialBridge"],
                input=(profile.password + "\n").encode(), capture_output=True, timeout=12, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            values = [line.split(b":", 2)[2] for line in result.stdout.splitlines() if line.startswith(b"xk:a:")]
            if len(values) == 1:
                return base64.b64decode(values[0], validate=True).decode("utf-8")
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        raise ConnectionFailure("saved_authentication_unavailable")

    def open_socket(self, profile: Profile, route: str):
        endpoint = (profile.host, profile.port)
        if route == "direct":
            return socket.create_connection(endpoint, timeout=5)
        config = self.json_file(self.root / "config.json")
        matches = [item for item in config["proxy_list"] if item.get("id") == profile.proxy_id]
        if len(matches) != 1:
            raise ConnectionFailure("saved_proxy_unavailable")
        proxy = matches[0]
        if (proxy.get("type") != 100 or proxy.get("host") not in {"127.0.0.1", "localhost"}
                or proxy.get("user_name") or proxy.get("password")):
            raise ConnectionFailure("unsupported_saved_proxy")
        return socks.create_connection(
            endpoint, timeout=5, proxy_type=socks.SOCKS5,
            proxy_addr=proxy["host"], proxy_port=int(proxy["port"]), proxy_rdns=True,
        )

    @contextmanager
    def connect(self, profile: Profile):
        keys = self.host_keys(profile)
        if not keys:
            raise ConnectionFailure("no_saved_host_key")
        routes = [("direct", profile, keys)]
        if profile.proxy_id != "0":
            routes.insert(0, ("saved_proxy", profile, keys))
        if profile.id in NAS_PROFILES:
            # The three public routes point to this same NAS. Require the
            # local Tailscale endpoint's saved key to match the original profile.
            nas = replace(profile, host=NAS_TAILSCALE, port=42)
            originals = {(item["type"], item["key"]) for item in keys}
            nas_keys = [item for item in self.host_keys(nas) if (item["type"], item["key"]) in originals]
            if nas_keys:
                routes.insert(0, ("tailscale", nas, nas_keys))
        for route, endpoint, route_keys in routes:
            transport = None
            sock = None
            try:
                sock = self.open_socket(endpoint, "saved_proxy" if route == "saved_proxy" else "direct")
                transport = paramiko.Transport(sock)
                transport.banner_timeout = 6
                transport.auth_timeout = 7
                algorithms = {item["type"] for item in route_keys}
                if "ssh-rsa" in algorithms:
                    algorithms.update(("rsa-sha2-256", "rsa-sha2-512"))
                options = transport.get_security_options()
                options.key_types = tuple(item for item in options.key_types if item in algorithms)
                if not options.key_types:
                    raise ConnectionFailure("unsupported_host_key")
                transport.start_client(timeout=7)
                key = transport.get_remote_server_key()
                if not any(item["type"] == key.get_name() and hmac.compare_digest(item["key"], key.get_base64()) for item in route_keys):
                    raise ConnectionFailure("host_key_mismatch")
                transport.auth_password(profile.user, self.password(profile), fallback=False)
                if not transport.is_authenticated():
                    raise ConnectionFailure("authentication_failed")
            except paramiko.AuthenticationException:
                if transport:
                    transport.close()
                raise ConnectionFailure("authentication_failed") from None
            except ConnectionFailure:
                if transport:
                    transport.close()
                raise
            except (OSError, EOFError, paramiko.SSHException):
                if transport:
                    transport.close()
                elif sock is not None:
                    sock.close()
                continue
            with transport:
                yield transport, route
            return
        raise ConnectionFailure("network_unreachable")


def execute(connection, command: str, *, timeout: int = 12) -> bytes:
    """Bound the entire exchange, stdout and stderr. Callers supply fixed commands."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    with connection.open_session(timeout=5) as channel:
        channel.settimeout(5)
        channel.exec_command(command)
        channel.shutdown_write()
        while time.monotonic() < deadline:
            if channel.recv_ready():
                output.extend(channel.recv(4096))
            if channel.recv_stderr_ready():
                output.extend(channel.recv_stderr(4096))
            if len(output) > 16384:
                raise ConnectionFailure("response_too_large")
            if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                if channel.recv_exit_status() != 0:
                    raise ConnectionFailure("operation_failed")
                return bytes(output)
            time.sleep(0.025)
    raise ConnectionFailure("operation_timeout")
