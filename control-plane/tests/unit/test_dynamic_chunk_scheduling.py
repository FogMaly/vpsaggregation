from __future__ import annotations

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
    Chunk,
    _Checkpoint,
    download_from_plan,
    report_payload,
    reset_endpoint_failure_cache,
)

CHUNK = 1024


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _start_provider(data: bytes, *, delay=None, corrupt_starts=frozenset()):
    """Range server; ``delay(start)`` returns seconds to stall before a GET."""
    state = SimpleNamespace(gets=[], lock=threading.Lock())

    class Handler(BaseHTTPRequestHandler):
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
                state.gets.append((start, time.monotonic()))
            if delay is not None:
                time.sleep(delay(start))
            payload = data[start : end + 1]
            if start in corrupt_starts:
                payload = bytes(len(payload))
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except OSError:
                pass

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


def _round_robin_plan(data: bytes, endpoints: dict[str, str], *, reassignment: bool, parallelism: int):
    provider_ids = list(endpoints)
    chunks = []
    for ordinal, offset in enumerate(range(0, len(data), CHUNK)):
        planned = provider_ids[ordinal % len(provider_ids)]
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": offset,
                "length": min(CHUNK, len(data) - offset),
                "provider_id": planned,
                "alternate_provider_ids": [item for item in provider_ids if item != planned],
                "sha256": _sha256(data[offset : offset + CHUNK]),
            }
        )
    plan = {
        "plan_id": "plan-dynamic",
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
        "auth_tokens_json": json.dumps(
            {provider_id: {"token": f"token-{provider_id}"} for provider_id in endpoints}
        ),
        "total_bytes": len(data),
        "requested_offset": 0,
        "requested_length": len(data),
        "parallelism": parallelism,
    }
    if reassignment:
        plan["chunk_reassignment"] = True
    return plan


@pytest.fixture(autouse=True)
def _loopback_data_plane():
    reset_endpoint_failure_cache()
    with patch("app.agent.consumer_downloader.is_safe_data_endpoint", return_value=True):
        yield
    reset_endpoint_failure_cache()


def _served_starts(state) -> list[int]:
    with state.lock:
        return [start for start, _ in state.gets]


def test_free_lane_steals_chunks_planned_on_a_slow_provider(tmp_path):
    data = os.urandom(16 * CHUNK)
    slow = _start_provider(data, delay=lambda start: 0.4)
    fast = _start_provider(data, delay=lambda start: 0.01)
    try:
        plan = _round_robin_plan(
            data,
            {"slow": slow.endpoint, "fast": fast.endpoint},
            reassignment=True,
            parallelism=2,
        )
        events: list[dict] = []
        result = download_from_plan(plan, tmp_path, progress_callback=events.append)

        assert Path(result["output_path"]).read_bytes() == data
        assert result["full_hash_verified"] is True
        # Static assignment would send eight chunks to the slow Provider.
        assert len(_served_starts(slow)) <= 3
        assert result["scheduler"]["mode"] == "dynamic"
        assert result["scheduler"]["reassigned_chunks"] >= 5
        planned = {chunk["chunk_id"]: chunk["provider_id"] for chunk in json.loads(plan["chunks_json"])}
        stolen = [
            event
            for event in events
            if event["status"] == "completed"
            and planned[event["chunk_id"]] == "slow"
            and event["provider_id"] == "fast"
        ]
        assert len(stolen) >= 5
        assert not [event for event in events if event["status"] == "failed"]
        metadata = json.loads(report_payload(result)["metadata_json"])
        assert metadata["scheduler"]["mode"] == "dynamic"
    finally:
        _stop(slow)
        _stop(fast)


def test_static_planned_order_without_control_plane_support(tmp_path):
    data = os.urandom(8 * CHUNK)
    slow = _start_provider(data, delay=lambda start: 0.05)
    fast = _start_provider(data)
    try:
        plan = _round_robin_plan(
            data,
            {"slow": slow.endpoint, "fast": fast.endpoint},
            reassignment=False,
            parallelism=2,
        )
        result = download_from_plan(plan, tmp_path)

        assert Path(result["output_path"]).read_bytes() == data
        assert sorted(_served_starts(slow)) == [ordinal * CHUNK for ordinal in range(0, 8, 2)]
        assert result["scheduler"] == {
            "mode": "static",
            "realtime_progress": False,
            "reassigned_chunks": 0,
            "hedges_started": 0,
            "hedges_won": 0,
            "splits": 0,
            "split_bytes": 0,
            "split_hash_retries": 0,
        }
    finally:
        _stop(slow)
        _stop(fast)


def test_environment_switch_restores_static_scheduling(tmp_path, monkeypatch):
    data = os.urandom(4 * CHUNK)
    first = _start_provider(data)
    second = _start_provider(data)
    try:
        monkeypatch.setenv("VPSAGG_DYNAMIC_CHUNK_SCHEDULING", "off")
        plan = _round_robin_plan(
            data,
            {"first": first.endpoint, "second": second.endpoint},
            reassignment=True,
            parallelism=2,
        )
        result = download_from_plan(plan, tmp_path)
        assert result["scheduler"]["mode"] == "static"
        assert sorted(_served_starts(first)) == [0, 2 * CHUNK]
    finally:
        _stop(first)
        _stop(second)


def test_idle_lane_hedges_a_straggler_and_the_loser_never_writes(tmp_path):
    data = os.urandom(4 * CHUNK)
    stall_seconds = 3.0
    # The slow Provider stalls on chunk 0 and then sends wrong bytes; only the
    # write guard keeps them out of the already committed file.
    slow = _start_provider(
        data,
        delay=lambda start: stall_seconds if start == 0 else 0.01,
        corrupt_starts={0},
    )
    fast = _start_provider(data, delay=lambda start: 0.02)
    try:
        plan = _round_robin_plan(
            data,
            {"slow": slow.endpoint, "fast": fast.endpoint},
            reassignment=True,
            parallelism=2,
        )
        events: list[dict] = []
        started = time.monotonic()
        with patch.object(consumer_downloader, "HEDGE_MIN_ELAPSED_SECONDS", 0.2), patch.object(
            consumer_downloader, "HEDGE_MEDIAN_FACTOR", 1.0
        ):
            result = download_from_plan(plan, tmp_path, progress_callback=events.append)
        elapsed = time.monotonic() - started

        output = Path(result["output_path"])
        assert output.read_bytes() == data
        assert elapsed < stall_seconds - 1.0
        assert result["providers_used"]["chunk-0"] == "fast"
        assert result["endpoints_used"]["chunk-0"]["hedged"] is True
        assert result["scheduler"]["hedges_started"] == 1
        assert result["scheduler"]["hedges_won"] == 1

        # Let the stalled attempt receive its corrupt bytes, then make sure it
        # reported nothing and wrote nothing.
        time.sleep(stall_seconds + 0.5)
        assert output.read_bytes() == data
        assert not [event for event in events if event["status"] == "failed"]
        # Realtime reports follow completion order, once per chunk.
        assert sorted(event["chunk_id"] for event in events if event["status"] == "completed") == [
            "chunk-0",
            "chunk-1",
            "chunk-2",
            "chunk-3",
        ]
        assert not list(tmp_path.glob("*.hedge-*"))
    finally:
        _stop(slow)
        _stop(fast)


def test_hashed_chunks_are_reported_once_durable_before_the_object_finishes(tmp_path):
    data = os.urandom(4 * CHUNK)
    provider = _start_provider(data, delay=lambda start: 0.2)
    try:
        plan = _round_robin_plan(
            data,
            {"only": provider.endpoint},
            reassignment=True,
            parallelism=1,
        )
        reported: list[tuple[str, float]] = []

        def progress(event: dict) -> None:
            if event["status"] == "completed":
                reported.append((event["chunk_id"], time.monotonic()))

        with patch.object(consumer_downloader, "CHECKPOINT_FLUSH_SECONDS", 0.0):
            result = download_from_plan(plan, tmp_path, progress_callback=progress)

        assert result["scheduler"]["realtime_progress"] is True
        assert [chunk_id for chunk_id, _ in reported] == [f"chunk-{index}" for index in range(4)]
        last_request = max(at for start, at in provider.gets if start == 3 * CHUNK)
        early = [chunk_id for chunk_id, at in reported if at < last_request]
        assert early == ["chunk-0", "chunk-1", "chunk-2"]
    finally:
        _stop(provider)


def test_full_object_progress_waits_for_the_final_hash_on_old_control_planes(tmp_path):
    data = os.urandom(3 * CHUNK)
    provider = _start_provider(data, delay=lambda start: 0.1)
    try:
        plan = _round_robin_plan(
            data,
            {"only": provider.endpoint},
            reassignment=False,
            parallelism=1,
        )
        reported: list[float] = []

        def progress(event: dict) -> None:
            if event["status"] == "completed":
                reported.append(time.monotonic())

        with patch.object(consumer_downloader, "CHECKPOINT_FLUSH_SECONDS", 0.0):
            result = download_from_plan(plan, tmp_path, progress_callback=progress)
        assert result["scheduler"]["realtime_progress"] is False
        last_request = max(at for start, at in provider.gets if start == 2 * CHUNK)
        assert len(reported) == 3
        assert all(at > last_request for at in reported)
    finally:
        _stop(provider)


def test_checkpoint_hands_out_each_durable_completion_once(tmp_path):
    chunks = [
        Chunk(
            chunk_id=f"chunk-{index}",
            ordinal=index,
            offset=index,
            length=1,
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=_sha256(bytes([index])),
        )
        for index in range(3)
    ]
    checkpoint = _Checkpoint(tmp_path / "payload.part", "c" * 64, len(chunks), chunks)
    checkpoint.open()
    try:
        for index, chunk in enumerate(chunks):
            consumer_downloader._pwrite_all(checkpoint.fd, bytes([index]), index)
            checkpoint.mark_completed(chunk, "provider-a")
        # The first completion is flushed at once; the rest wait for a batch.
        assert checkpoint.drain_durable() == [chunks[0].key]
        assert checkpoint.drain_durable() == []
        checkpoint.flush_if_due()
        assert checkpoint.drain_durable() == []
        with patch.object(consumer_downloader, "CHECKPOINT_FLUSH_SECONDS", 0.0):
            checkpoint.flush_if_due()
        assert checkpoint.drain_durable() == sorted([chunks[1].key, chunks[2].key])
        durable = json.loads(checkpoint.path.read_text(encoding="utf-8"))
        assert sorted(durable["completed"]) == sorted(chunk.key for chunk in chunks)
    finally:
        checkpoint.close(flush=False)
