#!/usr/bin/env python3
"""Tiny loopback-only control stub for the isolated Provider runtime.

It exists only to let ``vpsagg_data_plane.py`` complete its status and
inventory control loops while the data transfer itself is driven from an
offline plan.  It neither issues capabilities nor emulates production state.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


MAX_BODY_BYTES = 4 * 1024 * 1024
EVENT_LOCK = threading.Lock()


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


NODE_ID = _required_env("LAB_NODE_ID")
TOKEN_PATH = Path(_required_env("LAB_NODE_TOKEN_FILE"))
EVENT_PATH = Path(_required_env("LAB_CONTROL_EVENT_FILE"))
NODE_TOKEN = TOKEN_PATH.read_text(encoding="utf-8").strip()
if len(NODE_TOKEN.encode("utf-8")) < 16:
    raise RuntimeError("lab node token is invalid")


def _append_event(method: str, path: str, payload: Any) -> None:
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    event = {
        "method": method,
        "path": path,
        "payload_sha256": hashlib.sha256(encoded).hexdigest(),
    }
    if path == "/api/nodes/self/data-plane-status" and isinstance(payload, dict):
        event["sequence"] = payload.get("sequence")
        event["release_sha256"] = payload.get("release_sha256")
        event["process_id"] = payload.get("process_id")
        event["process_started_at_unix"] = payload.get(
            "process_started_at_unix"
        )
    elif path.endswith("/inventory") and isinstance(payload, dict):
        event["content_hash"] = payload.get("content_hash")
        event["endpoint_hint"] = payload.get("endpoint_hint")
        event["data_plane_sequence"] = payload.get("data_plane_sequence")
    line = json.dumps(event, ensure_ascii=True, separators=(",", ":")) + "\n"
    EVENT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with EVENT_LOCK:
        with EVENT_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())


class Handler(BaseHTTPRequestHandler):
    server_version = "VPSAggWireGuardLabControl/1"

    def do_PUT(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def _handle(self) -> None:
        supplied = self.headers.get("X-Node-Token", "")
        if not hmac.compare_digest(supplied, NODE_TOKEN):
            self.send_error(HTTPStatus.UNAUTHORIZED)
            return
        raw_length = self.headers.get("Content-Length", "0")
        if not raw_length.isascii() or not raw_length.isdigit():
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/nodes/self/data-plane-status" and self.command == "PUT":
            if not isinstance(payload, dict):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            response = {
                "node_id": NODE_ID,
                "sequence": payload.get("sequence"),
                "release_sha256": payload.get("release_sha256"),
                "process_id": payload.get("process_id"),
                "process_started_at_unix": payload.get(
                    "process_started_at_unix"
                ),
            }
        elif self.command == "POST" and self.path.startswith(
            f"/api/providers/{NODE_ID}/inventory"
        ):
            response = {"accepted": True}
        elif self.command == "DELETE" and self.path.startswith(
            f"/api/providers/{NODE_ID}/inventory/"
        ):
            response = {"deleted": True}
        else:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        _append_event(self.command, self.path, payload)
        encoded = json.dumps(response, separators=(",", ":")).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, _format: str, *_args: object) -> None:
        return


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 34011), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
