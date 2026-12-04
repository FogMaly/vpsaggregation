"""Smoke check for consumer report payload and report posting."""
from __future__ import annotations

import json
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agent.consumer_downloader import post_report, report_payload, report_url_for_plan


class CaptureHandler(BaseHTTPRequestHandler):
    received_headers: dict[str, str] = {}
    received_payload: dict = {}

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        CaptureHandler.received_headers = dict(self.headers)
        CaptureHandler.received_payload = json.loads(body)
        response = {"report_id": "rep-smoke", "status": "stored"}
        raw = json.dumps(response).encode("utf-8")
        self.send_response(HTTPStatus.CREATED)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args) -> None:
        return


def main() -> None:
    report = {
        "plan_id": "plan-smoke",
        "participant_id": "consumer-smoke",
        "bytes_transferred": 1024,
        "duration_ms": 10,
        "avg_mbps": 0.8192,
        "success": True,
        "error_code": None,
        "output_path": "/tmp/download",
        "content_hash": "sha256:" + "a" * 64,
        "actual_hash": "sha256:" + "a" * 64,
    }
    payload = report_payload(report)
    assert payload["plan_id"] == "plan-smoke"
    assert payload["success"] is True
    metadata = json.loads(payload["metadata_json"])
    assert metadata["output_path"] == "/tmp/download"

    server = ThreadingHTTPServer(("127.0.0.1", 0), CaptureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}/transfers/plans/plan-smoke/reports"
        result = post_report(url, report, api_key="node-key", timeout=5)
        assert result["report_id"] == "rep-smoke"
        assert CaptureHandler.received_headers["X-Api-Key"] == "node-key"
        assert CaptureHandler.received_payload["participant_id"] == "consumer-smoke"
        assert report_url_for_plan("http://control.local/api", "plan-1") == "http://control.local/api/transfers/plans/plan-1/reports"
        print("consumer_report_ok")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
