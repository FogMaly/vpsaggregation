"""IDM-style splitting of in-flight ranges in the dynamic chunk scheduler."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.agent import consumer_downloader
from app.agent.consumer_downloader import (
    _RangeWork,
    _split_point,
    download_from_plan,
    reset_endpoint_failure_cache,
)

KIB = 1024
CHUNK = 1024 * KIB
BLOCK = 8 * KIB


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _start_provider(data: bytes, *, rate=None, corrupt=None, refuse=None):
    """Range server sending ``rate`` bytes per second.

    ``corrupt(start)`` zeroes the response body and ``refuse(start)`` answers
    403 for a GET starting at ``start``.
    """
    state = SimpleNamespace(gets=[], sent=0, lock=threading.Lock())

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _range(self):
            start_raw, end_raw = self.headers["Range"].removeprefix("bytes=").split("-", 1)
            return int(start_raw), int(end_raw)

        def do_HEAD(self) -> None:
            start, end = self._range()
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()

        def do_GET(self) -> None:
            start, end = self._range()
            with state.lock:
                state.gets.append((start, end))
            if refuse is not None and refuse(start):
                self.send_response(HTTPStatus.FORBIDDEN)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            payload = data[start : end + 1]
            if corrupt is not None and corrupt(start):
                payload = bytes(len(payload))
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()
            try:
                for index in range(0, len(payload), BLOCK):
                    block = payload[index : index + BLOCK]
                    self.wfile.write(block)
                    self.wfile.flush()
                    with state.lock:
                        state.sent += len(block)
                    if rate is not None:
                        time.sleep(len(block) / rate)
            except OSError:
                # The consumer drops a connection whose range was cut short.
                self.close_connection = True

        def log_message(self, fmt: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.endpoint = f"http://127.0.0.1:{server.server_address[1]}/agent/files/test"
    state.server = server
    state.thread = thread
    return state


def _stop(state) -> None:
    state.server.shutdown()
    state.server.server_close()
    state.thread.join(timeout=5)


def _plan(data: bytes, assignments: list[str], endpoints: dict[str, str]) -> dict:
    chunks = []
    for ordinal, planned in enumerate(assignments):
        offset = ordinal * CHUNK
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": offset,
                "length": min(CHUNK, len(data) - offset),
                "provider_id": planned,
                "alternate_provider_ids": [item for item in endpoints if item != planned],
                "sha256": _sha256(data[offset : offset + CHUNK]),
            }
        )
    return {
        "plan_id": "plan-split",
        "consumer_id": "consumer-unit",
        "content_hash": f"sha256:{_sha256(data)}",
        "strategy": "multi_provider_range",
        "selected_providers_json": json.dumps(
            [
                {
                    "provider_id": provider_id,
                    "endpoint": endpoint,
                    "rate_allocation": {"parallelism_cap": 1},
                }
                for provider_id, endpoint in endpoints.items()
            ]
        ),
        "chunks_json": json.dumps(chunks),
        "auth_tokens_json": json.dumps({provider_id: {"token": "t"} for provider_id in endpoints}),
        "total_bytes": len(data),
        "requested_offset": 0,
        "requested_length": len(data),
        "parallelism": len(assignments),
        "chunk_reassignment": True,
    }


@pytest.fixture(autouse=True)
def _small_splits():
    reset_endpoint_failure_cache()
    with contextlib.ExitStack() as stack:
        stack.enter_context(
            patch("app.agent.consumer_downloader.is_safe_data_endpoint", return_value=True)
        )
        stack.enter_context(patch.object(consumer_downloader, "MIN_SPLIT_BYTES", 64 * KIB))
        stack.enter_context(patch.object(consumer_downloader, "SPLIT_ALIGN_BYTES", 4 * KIB))
        stack.enter_context(patch.object(consumer_downloader, "SCHEDULER_POLL_SECONDS", 0.1))
        yield
    reset_endpoint_failure_cache()


def _download(plan: dict, tmp_path: Path, events: list | None = None) -> dict:
    return download_from_plan(
        plan,
        tmp_path,
        progress_callback=(events.append if events is not None else None),
        token_resolver=lambda provider_id: "t",
    )


def _chunk0_starts(state) -> list[int]:
    with state.lock:
        return sorted(start for start, _ in state.gets if 0 < start < CHUNK)


def test_idle_lane_splits_the_slow_providers_in_flight_range(tmp_path):
    data = os.urandom(2 * CHUNK)
    slow = _start_provider(data, rate=128 * KIB)
    fast = _start_provider(data)
    try:
        plan = _plan(data, ["slow", "fast"], {"slow": slow.endpoint, "fast": fast.endpoint})
        events: list[dict] = []
        started = time.monotonic()
        result = _download(plan, tmp_path, events)
        elapsed = time.monotonic() - started

        assert Path(result["output_path"]).read_bytes() == data
        assert result["full_hash_verified"] is True
        scheduler = result["scheduler"]
        assert scheduler["mode"] == "dynamic"
        assert scheduler["splits"] >= 1
        assert scheduler["split_hash_retries"] == 0
        # The fast Provider took the far part of the slow Provider's chunk...
        assert _chunk0_starts(fast)
        # ...so the slow one stopped well short of the 8 s its chunk needs.
        with slow.lock:
            assert slow.sent < CHUNK // 2
        assert elapsed < 6
        assert result["endpoints_used"]["chunk-0"]["split_ranges"] >= 1
        # The control plane hears of each chunk once, from its primary.
        completed = [event for event in events if event["status"] == "completed"]
        assert sorted(event["chunk_id"] for event in completed) == ["chunk-0", "chunk-1"]
        assert next(e for e in completed if e["chunk_id"] == "chunk-0")["provider_id"] == "slow"
        assert not [event for event in events if event["status"] == "failed"]
    finally:
        _stop(slow)
        _stop(fast)


def test_split_range_with_bad_bytes_restarts_the_chunk_whole(tmp_path):
    data = os.urandom(2 * CHUNK)
    slow = _start_provider(data, rate=512 * KIB)
    # The fast Provider corrupts every byte of chunk 0 it serves, which it only
    # does as the helper of a split.
    fast = _start_provider(data, corrupt=lambda start: start < CHUNK)
    try:
        plan = _plan(data, ["slow", "fast"], {"slow": slow.endpoint, "fast": fast.endpoint})
        result = _download(plan, tmp_path)

        assert Path(result["output_path"]).read_bytes() == data
        assert result["full_hash_verified"] is True
        assert result["scheduler"]["splits"] >= 1
        assert result["scheduler"]["split_hash_retries"] == 1
        # The retry ran whole on the slow Provider, without further splits.
        assert "split_ranges" not in result["endpoints_used"]["chunk-0"]
        assert result["providers_used"]["chunk-0"] == "slow"
    finally:
        _stop(slow)
        _stop(fast)


def test_failed_split_range_is_finished_by_the_chunk_primary(tmp_path):
    data = os.urandom(2 * CHUNK)
    slow = _start_provider(data, rate=256 * KIB)
    fast = _start_provider(data, refuse=lambda start: start < CHUNK)
    try:
        plan = _plan(data, ["slow", "fast"], {"slow": slow.endpoint, "fast": fast.endpoint})
        events: list[dict] = []
        result = _download(plan, tmp_path, events)

        assert Path(result["output_path"]).read_bytes() == data
        assert result["scheduler"]["splits"] >= 1
        assert result["providers_used"] == {"chunk-0": "slow", "chunk-1": "fast"}
        # The helper's refusal is not the chunk's failure.
        assert not [event for event in events if event["status"] == "failed"]
        assert any(item.get("split_range") for item in result["endpoint_failovers"])
    finally:
        _stop(slow)
        _stop(fast)


def test_no_split_without_a_live_token_resolver(tmp_path):
    data = os.urandom(2 * CHUNK)
    slow = _start_provider(data, rate=1024 * KIB)
    fast = _start_provider(data)
    try:
        plan = _plan(data, ["slow", "fast"], {"slow": slow.endpoint, "fast": fast.endpoint})
        result = download_from_plan(plan, tmp_path)

        assert Path(result["output_path"]).read_bytes() == data
        assert result["scheduler"]["splits"] == 0
        assert _chunk0_starts(fast) == []
    finally:
        _stop(slow)
        _stop(fast)


def test_split_point_shares_the_rest_by_speed():
    patch_min = patch.object(consumer_downloader, "MIN_SPLIT_BYTES", 64 * KIB)
    patch_align = patch.object(consumer_downloader, "SPLIT_ALIGN_BYTES", 4 * KIB)
    with patch_min, patch_align:
        work = _RangeWork(start=0, end=CHUNK, position=0)
        # Unknown speeds: halve what is left.
        assert _split_point(work, None, None) == CHUNK // 2
        # A helper three times faster takes three quarters.
        assert _split_point(work, 1.0, 3.0) == CHUNK // 4
        # A stalled incumbent keeps only the minimum.
        assert _split_point(work, 1e-9, 1e9) == 64 * KIB
        # Too little left to give both sides the minimum.
        work.position = CHUNK - 100 * KIB
        assert _split_point(work, None, None) is None
        # Cuts stay aligned and ahead of what was already read.
        work.position = 123
        point = _split_point(work, None, None)
        assert point % (4 * KIB) == 0 and point >= 123 + 64 * KIB
