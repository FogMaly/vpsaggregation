"""Standalone stdlib runtime for FogNAS direct_https external transport nodes.

Provides two lightweight subcommands using only the Python standard library:
  - ``serve``: Runs ``provider_server`` on explicit loopback (default 127.0.0.1:18180)
    in ``token_tls_gateway`` + ``direct_https`` mode (zero Tailscale dependency),
    publishes authenticated data-plane status heartbeats every 15s, and runs
    generation-bound catalog sync / empty-catalog verification so the control plane
    marks ``provider_verified_up=true``.
  - ``tls-proxy``: Runs a bounded, streaming TLS 1.2+ reverse proxy (default
    0.0.0.0:18444 -> 127.0.0.1:18180) with zero whole-body buffering and full
    HTTP/1.1 Keep-Alive / Range / upload streaming support.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import logging
import os
import select
import signal
import socket
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.agent.data_endpoint_policy import is_loopback_host, is_safe_control_endpoint
from app.agent.provider_server import (
    TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    serve as serve_provider,
)
from app.agent.provider_sync import SyncError, request_json, sync_manifests

LOG = logging.getLogger("fognas-provider-runtime")

DEFAULT_LOOPBACK_HOST = "127.0.0.1"
DEFAULT_LOOPBACK_PORT = 18180
DEFAULT_TLS_LISTEN_HOST = "0.0.0.0"
DEFAULT_TLS_LISTEN_PORT = 18444
DEFAULT_HEARTBEAT_SECONDS = 15.0
DEFAULT_SYNC_SECONDS = 45.0
DEFAULT_MAX_TLS_CONNECTIONS = 128
DEFAULT_MAX_TLS_CONNECTIONS_PER_SOURCE = 32
# Must cover long multi-node POST /assemble calls (control plane allows up to 600s).
DEFAULT_TLS_IDLE_TIMEOUT = 600.0
# A client that completes the handshake but never sends a request holds a slot
# only this long, so idle connections cannot pin the pool for the idle timeout.
DEFAULT_TLS_FIRST_REQUEST_TIMEOUT = 10.0
_COPY_BUFFER_BYTES = 64 * 1024


def compute_release_sha256(agent_dir: Path) -> str:
    """Compute a deterministic SHA-256 fingerprint across local provider modules."""
    digest = hashlib.sha256()
    module_names = (
        "data_endpoint_policy.py",
        "provider_reverse.py",
        "provider_runtime.py",
        "provider_server.py",
        "provider_sync.py",
        "transfer_auth.py",
    )
    for name in module_names:
        path = agent_dir / name
        if path.is_file():
            digest.update(name.encode("ascii"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _normalize_control_api_base(control_url: str) -> str:
    base = control_url.strip().rstrip("/")
    if not base.endswith("/api"):
        base = f"{base}/api"
    if not is_safe_control_endpoint(base):
        raise ValueError("control_url must use HTTPS outside loopback")
    return base


class ProviderSupervisor:
    """Own loopback provider HTTP server, data-plane heartbeats, and catalog verification."""

    def __init__(
        self,
        *,
        root: Path,
        control_url: str,
        node_id: str,
        node_token: str,
        endpoint_base: str,
        bind_host: str = DEFAULT_LOOPBACK_HOST,
        bind_port: int = DEFAULT_LOOPBACK_PORT,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        sync_seconds: float = DEFAULT_SYNC_SECONDS,
        ca_file: Optional[str] = None,
        release_sha256: Optional[str] = None,
        health_instance: Optional[str] = None,
    ) -> None:
        if not is_loopback_host(bind_host):
            raise ValueError("Provider runtime must bind its cleartext listener to loopback only")
        self.root = root
        self.control_api = _normalize_control_api_base(control_url)
        self.node_id = node_id.strip()
        self.node_token = node_token.strip()
        self.endpoint_base = endpoint_base.strip().rstrip("/")
        if not self.node_id or not self.node_token:
            raise ValueError("node_id and node_token are required")
        if not self.endpoint_base.startswith("https://"):
            raise ValueError("endpoint_base must be an https:// URL")
        self.bind_host = bind_host
        self.bind_port = int(bind_port)
        self.heartbeat_seconds = max(5.0, min(float(heartbeat_seconds), 45.0))
        self.sync_seconds = max(10.0, float(sync_seconds))
        self.ca_file = (ca_file or "").strip() or None
        self.release_sha256 = release_sha256 or compute_release_sha256(Path(__file__).resolve().parent)
        self.health_instance = health_instance
        self.process_id = max(1, int(os.getpid()))
        self.process_started_at_unix = max(1, int(time.time()))
        self.sequence = 0
        self.verified = False
        self._last_catalog_fingerprint: Optional[str] = None
        self._last_sync_monotonic = 0.0
        self._stop_event = threading.Event()
        self._server = None
        self._server_thread: Optional[threading.Thread] = None

    def start_http_server(self) -> None:
        self._server = serve_provider(
            self.root,
            host=self.bind_host,
            port=self.bind_port,
            node_id=self.node_id,
            node_token=self.node_token,
            transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
            require_localapi_identity=False,
            health_instance=self.health_instance,
        )
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            name="fognas-provider-http",
            daemon=True,
        )
        self._server_thread.start()
        LOG.info(
            "provider_listener_started host=%s port=%s root=%s",
            self.bind_host,
            self.bind_port,
            self.root.resolve(),
        )

    def stop(self) -> None:
        self._stop_event.set()
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass

    def send_data_plane_heartbeat(self, *, reported_up: bool = True) -> dict:
        self.sequence += 1
        payload = {
            "sequence": self.sequence,
            "release_sha256": self.release_sha256,
            "process_id": self.process_id,
            "process_started_at_unix": self.process_started_at_unix,
            "observed_at_unix": int(datetime.now(timezone.utc).timestamp()),
            "modes": ["provider"],
            "reported_up": bool(reported_up),
            "provider_status": "healthy" if reported_up else "stopping",
            "consumer_status": "disabled",
            "promotion_status": "disabled",
        }
        response = request_json(
            "PUT",
            f"{self.control_api}/nodes/self/data-plane-status",
            payload,
            node_token=self.node_token,
            timeout=15,
            ca_file=self.ca_file,
        )
        if isinstance(response, dict) and not response.get("provider_verified_up"):
            self.verified = False
        return response if isinstance(response, dict) else {}

    def sync_catalog_once(self) -> dict:
        if self._server is None:
            raise RuntimeError("HTTP server is not running")
        catalog = self._server.vpsagg_catalog  # type: ignore[attr-defined]
        catalog.refresh()
        manifests = catalog.manifests(created_by=self.node_id)
        fingerprint = hashlib.sha256(
            json.dumps(
                [(m["content_hash"], m["size_bytes"], m["file_name"]) for m in manifests],
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        now_mono = time.monotonic()
        if (
            self.verified
            and fingerprint == self._last_catalog_fingerprint
            and (now_mono - self._last_sync_monotonic) < self.sync_seconds
        ):
            return {"skipped": True, "files": len(manifests)}

        if manifests:
            result = sync_manifests(
                manifests,
                control_url=self.control_api,
                provider_id=self.node_id,
                endpoint_base=self.endpoint_base,
                node_token=self.node_token,
                data_plane_sequence=self.sequence,
                data_plane_release_sha256=self.release_sha256,
                data_plane_process_id=self.process_id,
                data_plane_process_started_at_unix=self.process_started_at_unix,
                ca_file=self.ca_file,
            )
            self.verified = True
            self._last_catalog_fingerprint = fingerprint
            self._last_sync_monotonic = now_mono
            return result

        # Empty catalog: explicitly verify this generation so the node becomes schedulable for uploads
        verify_payload = {
            "sequence": self.sequence,
            "release_sha256": self.release_sha256,
            "process_id": self.process_id,
            "process_started_at_unix": self.process_started_at_unix,
        }
        response = request_json(
            "POST",
            f"{self.control_api}/nodes/self/provider-verify",
            verify_payload,
            node_token=self.node_token,
            timeout=15,
            ca_file=self.ca_file,
        )
        self.verified = bool(isinstance(response, dict) and response.get("provider_verified_up"))
        self._last_catalog_fingerprint = fingerprint
        self._last_sync_monotonic = now_mono
        return {"verified_empty_catalog": self.verified}

    def run_forever(self) -> int:
        self.start_http_server()
        try:
            while not self._stop_event.is_set():
                try:
                    self.send_data_plane_heartbeat(reported_up=True)
                    self.sync_catalog_once()
                except (SyncError, OSError, RuntimeError) as exc:
                    LOG.warning("data_plane_cycle_failed: %s", exc)
                self._stop_event.wait(self.heartbeat_seconds)
        finally:
            try:
                self.send_data_plane_heartbeat(reported_up=False)
            except Exception:
                pass
            self.stop()
        return 0


class StreamingTlsProxy:
    """Bounded TLS 1.2+ TCP reverse proxy forwarding directly to loopback provider."""

    def __init__(
        self,
        *,
        listen_host: str,
        listen_port: int,
        backend_host: str,
        backend_port: int,
        cert_file: Path,
        key_file: Path,
        max_connections: int = DEFAULT_MAX_TLS_CONNECTIONS,
        idle_timeout_seconds: float = DEFAULT_TLS_IDLE_TIMEOUT,
        max_connections_per_source: int = DEFAULT_MAX_TLS_CONNECTIONS_PER_SOURCE,
        first_request_timeout_seconds: float = DEFAULT_TLS_FIRST_REQUEST_TIMEOUT,
    ) -> None:
        if not is_loopback_host(backend_host):
            raise ValueError("TLS proxy backend_host must be loopback")
        if not cert_file.is_file() or not key_file.is_file():
            raise FileNotFoundError("TLS cert_file and key_file must exist")
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self.backend_host = backend_host
        self.backend_port = int(backend_port)
        self.idle_timeout_seconds = max(5.0, float(idle_timeout_seconds))
        self._slots = threading.BoundedSemaphore(max(1, min(int(max_connections), 512)))
        self.max_connections_per_source = max(1, int(max_connections_per_source))
        self.first_request_timeout_seconds = max(
            1.0, min(float(first_request_timeout_seconds), self.idle_timeout_seconds)
        )
        self._per_source: dict[str, int] = {}
        self._per_source_lock = threading.Lock()
        self._stop_event = threading.Event()

        self.ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_context.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
        self._listener: Optional[socket.socket] = None

    @staticmethod
    def _source_key(address) -> str:
        """Limit unit for a peer: the IPv4 address or the IPv6 /64."""
        try:
            ip = ipaddress.ip_address(str(address[0]).split("%", 1)[0])
        except (ValueError, IndexError, TypeError):
            return "unknown"
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None:
                return str(ip.ipv4_mapped)
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return str(ip)

    def _claim_source(self, key: str) -> bool:
        with self._per_source_lock:
            current = self._per_source.get(key, 0)
            if current >= self.max_connections_per_source:
                return False
            self._per_source[key] = current + 1
            return True

    def _release_source(self, key: str) -> None:
        with self._per_source_lock:
            current = self._per_source.get(key, 0) - 1
            if current > 0:
                self._per_source[key] = current
            else:
                self._per_source.pop(key, None)

    def _pipe(self, client_sock: ssl.SSLSocket, backend_sock: socket.socket) -> None:
        for sock in (client_sock, backend_sock):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            except OSError:
                pass
        sockets = [client_sock, backend_sock]
        client_sock.setblocking(False)
        backend_sock.setblocking(False)
        pending: dict[socket.socket, bytearray] = {client_sock: bytearray(), backend_sock: bytearray()}
        peer_of = {client_sock: backend_sock, backend_sock: client_sock}
        eof_from: set[socket.socket] = set()
        last_activity = time.monotonic()
        client_spoke = False

        while True:
            rlist: list[socket.socket] = []
            wlist: list[socket.socket] = []
            for sock in sockets:
                peer = peer_of[sock]
                if sock not in eof_from and len(pending[peer]) < _COPY_BUFFER_BYTES * 4:
                    rlist.append(sock)
                if pending[sock]:
                    wlist.append(sock)
            if not rlist and not wlist:
                break
            limit = self.idle_timeout_seconds if client_spoke else self.first_request_timeout_seconds
            timeout = max(0.2, min(2.0, limit - (time.monotonic() - last_activity)))
            readable, writable, _ = select.select(rlist, wlist, [], timeout)
            if not readable and not writable:
                if (time.monotonic() - last_activity) >= limit:
                    break
                continue
            last_activity = time.monotonic()

            for sock in readable:
                peer = peer_of[sock]
                try:
                    data = sock.recv(_COPY_BUFFER_BYTES)
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                    continue
                except OSError:
                    eof_from.add(sock)
                    continue
                if not data:
                    eof_from.add(sock)
                    if not pending[peer]:
                        try:
                            peer.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                else:
                    pending[peer].extend(data)
                    if sock is client_sock:
                        client_spoke = True

            for sock in writable:
                buf = pending[sock]
                if not buf:
                    continue
                try:
                    sent = sock.send(buf)
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                    continue
                except OSError:
                    return
                if sent > 0:
                    del buf[:sent]
                    if not buf and peer_of[sock] in eof_from:
                        try:
                            sock.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass

            if len(eof_from) == 2 and not pending[client_sock] and not pending[backend_sock]:
                break

    def _handle_connection(self, raw_sock: socket.socket, source_key: str = "unknown") -> None:
        tls_sock: Optional[ssl.SSLSocket] = None
        backend_sock: Optional[socket.socket] = None
        try:
            raw_sock.settimeout(10.0)
            try:
                raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            tls_sock = self.ssl_context.wrap_socket(raw_sock, server_side=True)
            backend_sock = socket.create_connection((self.backend_host, self.backend_port), timeout=5.0)
            try:
                backend_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            self._pipe(tls_sock, backend_sock)
        except (ssl.SSLError, OSError):
            pass
        finally:
            for s in (backend_sock, tls_sock, raw_sock):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            self._release_source(source_key)
            self._slots.release()

    def serve_forever(self) -> int:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.listen_host, self.listen_port))
        listener.listen(128)
        listener.settimeout(1.0)
        self._listener = listener
        LOG.info(
            "provider_tls_proxy_listening host=%s port=%s backend=%s:%s",
            self.listen_host,
            self.listen_port,
            self.backend_host,
            self.backend_port,
        )
        try:
            while not self._stop_event.is_set():
                try:
                    raw_sock, addr = listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop_event.is_set():
                        break
                    continue
                source_key = self._source_key(addr)
                if not self._claim_source(source_key):
                    try:
                        raw_sock.close()
                    except OSError:
                        pass
                    continue
                if not self._slots.acquire(blocking=False):
                    self._release_source(source_key)
                    try:
                        raw_sock.close()
                    except OSError:
                        pass
                    continue
                worker = threading.Thread(
                    target=self._handle_connection,
                    args=(raw_sock, source_key),
                    daemon=True,
                )
                worker.start()
        finally:
            try:
                listener.close()
            except OSError:
                pass
        return 0

    def stop(self) -> None:
        self._stop_event.set()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass


def _install_signal_handlers(stop_cb) -> None:
    def _handle(_signum, _frame):
        stop_cb()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle)
            except (ValueError, OSError):
                pass


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(
        level=os.environ.get("VPSAGG_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description="FogNAS direct_https external provider runtime")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_p = sub.add_parser("serve", help="Run loopback provider server + data-plane supervisor")
    serve_p.add_argument("--root", default=os.environ.get("VPSAGG_PROVIDER_ROOT", "/srv/fognas-provider"))
    serve_p.add_argument("--control-url", default=os.environ.get("VPSAGG_CONTROL_URL", ""))
    serve_p.add_argument("--node-id", default=os.environ.get("VPSAGG_NODE_ID", ""))
    serve_p.add_argument("--node-token", default=os.environ.get("VPSAGG_NODE_TOKEN", ""))
    serve_p.add_argument("--endpoint-base", default=os.environ.get("VPSAGG_PROVIDER_ENDPOINT", ""))
    serve_p.add_argument("--bind-host", default=os.environ.get("VPSAGG_PROVIDER_BIND_HOST", DEFAULT_LOOPBACK_HOST))
    serve_p.add_argument("--bind-port", type=int, default=int(os.environ.get("VPSAGG_PROVIDER_BIND_PORT", DEFAULT_LOOPBACK_PORT)))
    serve_p.add_argument("--heartbeat-seconds", type=float, default=float(os.environ.get("VPSAGG_DATA_PLANE_HEARTBEAT_SECONDS", DEFAULT_HEARTBEAT_SECONDS)))
    serve_p.add_argument("--sync-seconds", type=float, default=float(os.environ.get("VPSAGG_PROVIDER_SYNC_SECONDS", DEFAULT_SYNC_SECONDS)))
    serve_p.add_argument("--ca-file", default=os.environ.get("VPSAGG_CONTROL_CA_FILE", ""))

    tls_p = sub.add_parser("tls-proxy", help="Run streaming TLS 1.2+ proxy forwarding to loopback provider")
    tls_p.add_argument("--listen-host", default=os.environ.get("VPSAGG_TLS_LISTEN_HOST", DEFAULT_TLS_LISTEN_HOST))
    tls_p.add_argument("--listen-port", type=int, default=int(os.environ.get("VPSAGG_TLS_LISTEN_PORT", DEFAULT_TLS_LISTEN_PORT)))
    tls_p.add_argument("--backend-host", default=os.environ.get("VPSAGG_PROVIDER_BIND_HOST", DEFAULT_LOOPBACK_HOST))
    tls_p.add_argument("--backend-port", type=int, default=int(os.environ.get("VPSAGG_PROVIDER_BIND_PORT", DEFAULT_LOOPBACK_PORT)))
    tls_p.add_argument("--cert", default=os.environ.get("VPSAGG_TLS_CERT_FILE", "/etc/fognas-provider/server.crt"))
    tls_p.add_argument("--key", default=os.environ.get("VPSAGG_TLS_KEY_FILE", "/etc/fognas-provider/server.key"))
    tls_p.add_argument("--max-connections", type=int, default=int(os.environ.get("VPSAGG_TLS_MAX_CONNECTIONS", DEFAULT_MAX_TLS_CONNECTIONS)))
    tls_p.add_argument(
        "--max-connections-per-source",
        type=int,
        default=int(os.environ.get("VPSAGG_TLS_MAX_CONNECTIONS_PER_SOURCE", DEFAULT_MAX_TLS_CONNECTIONS_PER_SOURCE)),
    )

    args = parser.parse_args(argv)
    if args.command == "serve":
        sup = ProviderSupervisor(
            root=Path(args.root),
            control_url=args.control_url,
            node_id=args.node_id,
            node_token=args.node_token,
            endpoint_base=args.endpoint_base,
            bind_host=args.bind_host,
            bind_port=args.bind_port,
            heartbeat_seconds=args.heartbeat_seconds,
            sync_seconds=args.sync_seconds,
            ca_file=args.ca_file,
        )
        _install_signal_handlers(sup.stop)
        return sup.run_forever()

    proxy = StreamingTlsProxy(
        listen_host=args.listen_host,
        listen_port=args.listen_port,
        backend_host=args.backend_host,
        backend_port=args.backend_port,
        cert_file=Path(args.cert),
        key_file=Path(args.key),
        max_connections=args.max_connections,
        max_connections_per_source=args.max_connections_per_source,
    )
    _install_signal_handlers(proxy.stop)
    return proxy.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
