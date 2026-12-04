from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import threading
import time
import unittest
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.agent.consumer_downloader import (
    ADAPTIVE_RANGE_TARGET_SECONDS,
    CHECKPOINT_FLUSH_CHUNKS,
    INITIAL_ADAPTIVE_RANGE_BYTES,
    MAX_ADAPTIVE_RANGE_BYTES,
    MAX_PARALLELISM,
    MIN_ADAPTIVE_RANGE_BYTES,
    Chunk,
    ChunkIntegrityError,
    DownloadError,
    DownloadInterrupted,
    EndpointCandidate,
    Provider,
    RangeResponseError,
    _Checkpoint,
    _download_range,
    _part_path,
    _providers,
    download_from_plan,
    report_payload,
    reset_endpoint_failure_cache,
)
from app.agent.consumer_worker import WorkerError, _Lease, request_json
from app.agent.tailscale_localapi import TailscaleLocalAPIError


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def start_data_server(
    data: bytes,
    *,
    reject_ranges: bool = False,
    fail_once: set[str] | None = None,
    short_once: set[str] | None = None,
    delay: float = 0.0,
):
    state = SimpleNamespace(
        records=[],
        head_records=[],
        counts=Counter(),
        fail_once=set(fail_once or set()),
        short_once=set(short_once or set()),
        active=0,
        max_active=0,
        lock=threading.Lock(),
    )

    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            range_header = self.headers.get("Range")
            with state.lock:
                state.head_records.append(
                    {
                        "range": range_header,
                        "authorization": self.headers.get("Authorization"),
                        "plan_id": self.headers.get("X-VPSAgg-Plan-ID"),
                        "consumer_id": self.headers.get("X-VPSAgg-Consumer-ID"),
                    }
                )
            if not range_header or reject_ranges:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return
            spec = range_header.removeprefix("bytes=")
            start_raw, end_raw = spec.split("-", 1)
            start, end = int(start_raw), int(end_raw)
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()

        def do_GET(self) -> None:
            range_header = self.headers.get("Range")
            with state.lock:
                state.records.append(
                    {
                        "range": range_header,
                        "authorization": self.headers.get("Authorization"),
                        "plan_id": self.headers.get("X-VPSAgg-Plan-ID"),
                        "consumer_id": self.headers.get("X-VPSAgg-Consumer-ID"),
                    }
                )
                state.counts[range_header or "direct"] += 1

            if not range_header:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if reject_ranges:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if range_header in state.fail_once:
                with state.lock:
                    state.fail_once.remove(range_header)
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                return

            spec = range_header.removeprefix("bytes=")
            start_raw, end_raw = spec.split("-", 1)
            start, end = int(start_raw), int(end_raw)
            payload = data[start : end + 1]
            with state.lock:
                state.active += 1
                state.max_active = max(state.max_active, state.active)
            try:
                if delay:
                    time.sleep(delay)
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.end_headers()
                if range_header in state.short_once:
                    with state.lock:
                        state.short_once.remove(range_header)
                    self.wfile.write(payload[: max(1, len(payload) // 2)])
                    self.close_connection = True
                    return
                self.wfile.write(payload)
            finally:
                with state.lock:
                    state.active -= 1

        def log_message(self, fmt: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}/agent/files/test"
    return server, thread, state, endpoint


def stop_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def chunk_plan(
    data: bytes,
    endpoint: str,
    *,
    offset: int = 0,
    length: int | None = None,
    chunk_size: int = 512,
    provider_id: str = "consumer-unit",
    alternate: tuple[str, str] | None = None,
    alternate_endpoint: str | None = None,
    strategy: str = "single_provider_range",
    provider_caps: dict[str, int] | None = None,
) -> dict:
    requested_length = len(data) - offset if length is None else length
    providers = [{"provider_id": provider_id, "endpoint": endpoint}]
    alternates: list[str] = []
    if alternate:
        alternate_id, alternate_token = alternate
        providers.append({"provider_id": alternate_id, "endpoint": alternate_endpoint})
        alternates.append(alternate_id)
    else:
        alternate_token = ""
    for provider in providers:
        cap = (provider_caps or {}).get(provider["provider_id"])
        if cap is not None:
            provider["rate_allocation"] = {"parallelism_cap": cap}
    chunks = []
    cursor = offset
    ordinal = 0
    while cursor < offset + requested_length:
        current_length = min(chunk_size, offset + requested_length - cursor)
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": cursor,
                "length": current_length,
                "provider_id": provider_id,
                "alternate_provider_ids": alternates,
                "sha256": sha256(data[cursor : cursor + current_length]),
            }
        )
        cursor += current_length
        ordinal += 1
    return {
        "plan_id": "plan-unit",
        "consumer_id": "consumer-unit",
        "content_hash": f"sha256:{sha256(data)}",
        "strategy": strategy,
        "selected_providers_json": json.dumps(providers),
        "chunks_json": json.dumps(chunks),
        "auth_tokens_json": json.dumps(
            {
                provider_id: {"token": "primary-token"},
                **({alternate[0]: {"token": alternate_token}} if alternate else {}),
            }
        ),
        "total_bytes": len(data),
        "requested_offset": offset,
        "requested_length": requested_length,
        "parallelism": 4,
    }


class ConsumerDownloaderTests(unittest.TestCase):
    def test_rejects_non_sha256_content_hash_before_building_output_path(self):
        plan = {
            "plan_id": "unsafe-plan",
            "consumer_id": "consumer-unit",
            "content_hash": "../../escaped",
            "selected_providers": [
                {"provider_id": "provider", "endpoint": "http://127.0.0.1:1/file"}
            ],
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "sha256"):
                download_from_plan(plan, root)
            self.assertEqual(list(root.iterdir()), [])

    def test_legacy_whole_file_chunk_marker_uses_plain_get(self):
        data = b"legacy-whole-file-marker" * 16
        server, thread, state, endpoint = start_data_server(data)
        try:
            content_hash = f"sha256:{sha256(data)}"
            plan = {
                "plan_id": "legacy-marker-plan",
                "consumer_id": "consumer-unit",
                "content_hash": content_hash,
                "selected_providers_json": json.dumps(
                    [{"provider_id": "consumer-unit", "endpoint": endpoint}]
                ),
                "auth_tokens_json": json.dumps(
                    {"consumer-unit": {"token": "legacy-token"}}
                ),
                "chunks_json": json.dumps(
                    [
                        {
                            "mode": "whole_file",
                            "content_hash": content_hash,
                            "size_bytes": len(data),
                            "chunk_size": 1024,
                        }
                    ]
                ),
            }
            with TemporaryDirectory() as tmp:
                result = download_from_plan(plan, Path(tmp))
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                self.assertTrue(result["full_hash_verified"])
            self.assertEqual(len(state.records), 1)
            self.assertIsNone(state.records[0]["range"])
            self.assertEqual(state.records[0]["authorization"], "Bearer legacy-token")
        finally:
            stop_server(server, thread)

    def test_parallel_primary_fails_over_to_single_lane_fallback(self):
        data = bytes(range(256)) * 32
        bad_server, bad_thread, bad_state, bad_endpoint = start_data_server(data, reject_ranges=True)
        good_server, good_thread, good_state, good_endpoint = start_data_server(data, delay=0.05)
        try:
            plan = chunk_plan(
                data,
                bad_endpoint,
                offset=256,
                length=2048,
                chunk_size=512,
                alternate=("provider-b", "fallback-token"),
                alternate_endpoint=good_endpoint,
                strategy="multi_provider_range",
                provider_caps={"consumer-unit": 4, "provider-b": 1},
            )
            events: list[dict] = []
            with TemporaryDirectory() as tmp:
                with patch(
                    "app.agent.consumer_downloader.is_safe_data_endpoint",
                    return_value=True,
                ):
                    result = download_from_plan(plan, Path(tmp), progress_callback=events.append)
                output = Path(result["output_path"]).read_bytes()
                self.assertEqual(output, data[256:2304])
                self.assertTrue(result["success"])
                self.assertFalse(result["full_hash_verified"])
                self.assertNotEqual(result["actual_hash"], plan["content_hash"])
                self.assertEqual(result["bytes_transferred"], 2048)
                self.assertEqual(list(Path(tmp).glob("*.checkpoint.json")), [])
                metadata = json.loads(report_payload(result)["metadata_json"])
                self.assertEqual(metadata["range"], {"offset": 256, "length": 2048, "total_bytes": len(data)})

            self.assertEqual(good_state.max_active, 1)
            provider_failures = [
                event
                for event in events
                if event["attempt_scope"] == "provider" and event["status"] == "failed"
            ]
            self.assertEqual(len(provider_failures), 4)
            self.assertTrue(all(event["provider_id"] == "consumer-unit" for event in provider_failures))
            self.assertEqual(len([event for event in events if event["status"] == "completed"]), 4)
            self.assertEqual(result["providers_failed"], ["consumer-unit"])
            self.assertTrue(all(record["authorization"] == "Bearer fallback-token" for record in good_state.records))
            self.assertTrue(all(record["plan_id"] == "plan-unit" for record in good_state.records))
            self.assertTrue(all(record["consumer_id"] == "consumer-unit" for record in good_state.records))
            self.assertTrue(
                all(
                    evidence["provider_parallelism_cap"] == 1
                    for evidence in result["endpoints_used"].values()
                )
            )
            self.assertEqual(len(bad_state.records), 0)
            evidence = json.loads(report_payload(result)["metadata_json"])["endpoint_evidence"]
            self.assertEqual(
                [(item["provider_id"], item["result"]) for item in evidence],
                [("consumer-unit", "rejected"), ("provider-b", "validated")],
            )
        finally:
            stop_server(bad_server, bad_thread)
            stop_server(good_server, good_thread)

    def test_primary_provider_parallelism_cap_is_enforced_for_non_localapi(self):
        data = os.urandom(4096)
        server, thread, state, endpoint = start_data_server(data, delay=0.05)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=512,
                provider_caps={"consumer-unit": 2},
            )
            with TemporaryDirectory() as tmp:
                result = download_from_plan(plan, Path(tmp))
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
            self.assertEqual(state.max_active, 2)
            self.assertTrue(
                all(
                    evidence["provider_parallelism_cap"] == 2
                    for evidence in result["endpoints_used"].values()
                )
            )
        finally:
            stop_server(server, thread)

    def test_provider_parallelism_cap_parser_is_fail_safe_for_old_or_bad_payloads(self):
        endpoint = "http://127.0.0.1:18080/agent/files/test"
        allocations = (
            (None, 1),
            ({}, 1),
            ({"parallelism_cap": True}, 1),
            ({"parallelism_cap": 0}, 1),
            ({"parallelism_cap": MAX_PARALLELISM + 1}, 1),
            ({"parallelism_cap": "4"}, 1),
            ({"parallelism_cap": 4}, 4),
            (json.dumps({"parallelism_cap": 3}), 3),
        )
        for allocation, expected in allocations:
            with self.subTest(allocation=allocation):
                provider = {
                    "provider_id": "consumer-unit",
                    "endpoint": endpoint,
                }
                if allocation is not None:
                    provider["rate_allocation"] = allocation
                parsed = _providers(
                    {
                        "consumer_id": "consumer-unit",
                        "selected_providers": [provider],
                    }
                )
                self.assertEqual(parsed["consumer-unit"].parallelism_cap, expected)

    def test_partial_nonempty_range_without_chunk_hash_fails_before_provider_request(self):
        data = b"partial-range-requires-integrity" * 64
        server, thread, state, endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                offset=1,
                length=len(data) - 2,
                chunk_size=256,
            )
            chunks = json.loads(plan["chunks_json"])
            chunks[0]["sha256"] = None
            plan["chunks_json"] = json.dumps(chunks)
            with TemporaryDirectory() as tmp:
                output_dir = Path(tmp)
                with self.assertRaisesRegex(ValueError, "partial range chunk"):
                    download_from_plan(plan, output_dir)
                self.assertEqual(list(output_dir.iterdir()), [])
            self.assertEqual(state.head_records, [])
            self.assertEqual(state.records, [])
        finally:
            stop_server(server, thread)

    def test_atomic_checkpoint_resumes_only_completed_chunks(self):
        data = b"checkpoint-data-" * 256
        midpoint = len(data) // 2
        second_range = f"bytes={midpoint}-{len(data) - 1}"
        server, thread, state, endpoint = start_data_server(data, fail_once={second_range})
        try:
            plan = chunk_plan(data, endpoint, chunk_size=midpoint)
            plan["parallelism"] = 1
            with TemporaryDirectory() as tmp:
                output_dir = Path(tmp)
                with self.assertRaises(DownloadError):
                    download_from_plan(plan, output_dir)
                output_name = plan["content_hash"].replace(":", "_")
                part_path = _part_path(
                    output_dir / output_name,
                    plan,
                    resumable=True,
                )
                checkpoint_path = part_path.with_name(
                    f"{part_path.name}.checkpoint.json"
                )
                checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                self.assertEqual(len(checkpoint["completed"]), 1)

                events: list[dict] = []
                result = download_from_plan(plan, output_dir, progress_callback=events.append)
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                self.assertEqual(result["resumed_chunk_count"], 1)
                self.assertTrue(any(event["resumed"] for event in events))
                self.assertFalse(checkpoint_path.exists())
            self.assertEqual(state.counts[f"bytes=0-{midpoint - 1}"], 1)
            self.assertEqual(state.counts[second_range], 2)
        finally:
            stop_server(server, thread)

    def test_checkpoint_never_reuses_an_unhashed_chunk(self):
        data = b"unhashed-checkpoint-data-" * 256
        midpoint = len(data) // 2
        second_range = f"bytes={midpoint}-{len(data) - 1}"
        server, thread, state, endpoint = start_data_server(data, fail_once={second_range})
        try:
            plan = chunk_plan(data, endpoint, chunk_size=midpoint)
            plan["parallelism"] = 1
            chunks = json.loads(plan["chunks_json"])
            for chunk in chunks:
                chunk["sha256"] = None
            plan["chunks_json"] = json.dumps(chunks)
            with TemporaryDirectory() as tmp:
                output_dir = Path(tmp)
                with self.assertRaises(DownloadError):
                    download_from_plan(plan, output_dir)

                result = download_from_plan(plan, output_dir)
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                self.assertEqual(result["resumed_chunk_count"], 0)
            self.assertEqual(state.counts[f"bytes=0-{midpoint - 1}"], 2)
            self.assertEqual(state.counts[second_range], 2)
        finally:
            stop_server(server, thread)

    def test_checkpoint_batches_durable_snapshots_without_marking_unflushed_data(self):
        chunk_count = CHECKPOINT_FLUSH_CHUNKS + 3
        chunks = [
            Chunk(
                chunk_id=f"chunk-{index}",
                ordinal=index,
                offset=index,
                length=1,
                provider_id="provider-a",
                alternate_provider_ids=(),
                sha256=sha256(bytes([index % 251])),
            )
            for index in range(chunk_count)
        ]
        with TemporaryDirectory() as tmp:
            part_path = Path(tmp) / "payload.part"
            checkpoint = _Checkpoint(part_path, "f" * 64, chunk_count, chunks)
            with patch.object(checkpoint, "_write", wraps=checkpoint._write) as writes:
                checkpoint.open()
                for index, chunk in enumerate(chunks):
                    os.pwrite(checkpoint.fd, bytes([index % 251]), index)
                    checkpoint.mark_completed(chunk, "provider-a")

                # Initial empty snapshot, first durable chunk, then one batch;
                # the trailing window remains deliberately unadvertised.
                self.assertEqual(writes.call_count, 3)
                durable = json.loads(checkpoint.path.read_text(encoding="utf-8"))
                self.assertEqual(
                    len(durable["completed"]),
                    1 + CHECKPOINT_FLUSH_CHUNKS,
                )
                checkpoint.close(flush=False)

            recovered = _Checkpoint(part_path, "f" * 64, chunk_count, chunks)
            recovered.open()
            try:
                self.assertEqual(
                    len(recovered.completed),
                    1 + CHECKPOINT_FLUSH_CHUNKS,
                )
                self.assertNotIn(chunks[-1].key, recovered.completed)
            finally:
                recovered.close(flush=False)

    def test_checkpoint_flush_orders_partial_file_before_completion_snapshot(self):
        chunk = Chunk(
            chunk_id="chunk-0",
            ordinal=0,
            offset=0,
            length=1,
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(b"x"),
        )
        with TemporaryDirectory() as tmp:
            checkpoint = _Checkpoint(Path(tmp) / "payload.part", "a" * 64, 1, [chunk])
            checkpoint.open()
            os.pwrite(checkpoint.fd, b"x", 0)
            order: list[str] = []
            real_fsync = os.fsync

            def record_fsync(descriptor: int) -> None:
                if descriptor == checkpoint.fd:
                    order.append("data")
                real_fsync(descriptor)

            original_write = checkpoint._write

            def record_write() -> None:
                order.append("checkpoint")
                original_write()

            with patch("app.agent.consumer_downloader.os.fsync", side_effect=record_fsync):
                with patch.object(checkpoint, "_write", side_effect=record_write):
                    checkpoint.mark_completed(chunk, "provider-a")
            checkpoint.close(flush=False)

            self.assertGreaterEqual(len(order), 2)
            self.assertEqual(order[0], "data")
            self.assertEqual(order[1], "checkpoint")

    def test_non_batched_checkpoint_persists_every_reportable_chunk(self):
        chunks = [
            Chunk(
                chunk_id=f"chunk-{index}",
                ordinal=index,
                offset=index,
                length=1,
                provider_id="provider-a",
                alternate_provider_ids=(),
                sha256=sha256(bytes([index])),
            )
            for index in range(3)
        ]
        with TemporaryDirectory() as tmp:
            checkpoint = _Checkpoint(
                Path(tmp) / "payload.part",
                "b" * 64,
                len(chunks),
                chunks,
                batch_writes=False,
            )
            with patch.object(checkpoint, "_write", wraps=checkpoint._write) as writes:
                checkpoint.open()
                for index, chunk in enumerate(chunks):
                    os.pwrite(checkpoint.fd, bytes([index]), index)
                    checkpoint.mark_completed(chunk, "provider-a")
                self.assertEqual(writes.call_count, 1 + len(chunks))
                self.assertFalse(checkpoint.pending)
                checkpoint.close(flush=False)

    def test_partial_checkpoint_prefix_is_reused_only_after_local_hash_validation(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES * 3)
        chunk = Chunk(
            chunk_id="chunk-partial",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        with TemporaryDirectory() as tmp:
            part_path = Path(tmp) / "payload.part"
            checkpoint = _Checkpoint(part_path, "c" * 64, len(data), [chunk])
            checkpoint.open()
            os.pwrite(checkpoint.fd, data[:INITIAL_ADAPTIVE_RANGE_BYTES], 0)
            checkpoint.mark_partial(
                chunk,
                INITIAL_ADAPTIVE_RANGE_BYTES,
                sha256(data[:INITIAL_ADAPTIVE_RANGE_BYTES]),
            )
            checkpoint.close(flush=False)

            restored = _Checkpoint(part_path, "c" * 64, len(data), [chunk])
            restored.open()
            self.assertEqual(
                restored.partial_bytes(chunk),
                INITIAL_ADAPTIVE_RANGE_BYTES,
            )
            restored.close(flush=False)

            descriptor = os.open(part_path, os.O_RDWR)
            try:
                os.pwrite(descriptor, b"tampered", 0)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

            rejected = _Checkpoint(part_path, "c" * 64, len(data), [chunk])
            rejected.open()
            try:
                self.assertEqual(rejected.partial_bytes(chunk), 0)
                durable = json.loads(rejected.path.read_text(encoding="utf-8"))
                self.assertEqual(durable["partial"], {})
            finally:
                rejected.close(flush=False)

    def test_adaptive_range_resumes_a_durable_prefix_inside_one_chunk(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES * 3)
        chunk = Chunk(
            chunk_id="chunk-intra-resume",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://127.0.0.1:1/file",
                    path_type="lan",
                    transport_security="loopback",
                    candidate_index=0,
                    transport_mode="loopback",
                ),
            ),
        )
        with TemporaryDirectory() as tmp:
            part_path = Path(tmp) / "payload.part"
            checkpoint = _Checkpoint(part_path, "d" * 64, len(data), [chunk])
            checkpoint.open()
            first_starts: list[int] = []

            def interrupted_fetch(_provider, *, start, length, **_kwargs):
                first_starts.append(start)
                if start:
                    raise DownloadInterrupted("simulated worker restart")
                return (
                    data[start : start + length],
                    {"transport_mode": "loopback"},
                    ADAPTIVE_RANGE_TARGET_SECONDS,
                )

            with patch(
                "app.agent.consumer_downloader._fetch_range_segment",
                side_effect=interrupted_fetch,
            ):
                with self.assertRaisesRegex(DownloadInterrupted, "worker restart"):
                    _download_range(
                        provider,
                        chunk,
                        destination_offset=0,
                        fd=checkpoint.fd,
                        token="initial",
                        plan_id="plan-intra-resume",
                        consumer_id="consumer-a",
                        total_bytes=len(data),
                        timeout=60,
                        token_resolver=lambda _provider_id: "renewed",
                        range_progress_callback=lambda count, digest: checkpoint.mark_partial(
                            chunk,
                            count,
                            digest,
                        ),
                    )
            self.assertEqual(first_starts[0], 0)
            checkpoint.close(flush=False)

            recovered = _Checkpoint(part_path, "d" * 64, len(data), [chunk])
            recovered.open()
            resume_bytes = recovered.partial_bytes(chunk)
            self.assertEqual(resume_bytes, INITIAL_ADAPTIVE_RANGE_BYTES)
            resumed_starts: list[int] = []

            def resumed_fetch(_provider, *, start, length, **_kwargs):
                resumed_starts.append(start)
                return (
                    data[start : start + length],
                    {"transport_mode": "loopback"},
                    ADAPTIVE_RANGE_TARGET_SECONDS,
                )

            with patch(
                "app.agent.consumer_downloader._fetch_range_segment",
                side_effect=resumed_fetch,
            ):
                received, evidence = _download_range(
                    provider,
                    chunk,
                    destination_offset=0,
                    fd=recovered.fd,
                    token="initial",
                    plan_id="plan-intra-resume",
                    consumer_id="consumer-a",
                    total_bytes=len(data),
                    timeout=60,
                    token_resolver=lambda _provider_id: "renewed",
                    resume_bytes=resume_bytes,
                    range_progress_callback=lambda count, digest: recovered.mark_partial(
                        chunk,
                        count,
                        digest,
                    ),
                )
            recovered.mark_completed(chunk, "provider-a")
            recovered.close()

            self.assertEqual(received, len(data))
            self.assertEqual(resumed_starts[0], INITIAL_ADAPTIVE_RANGE_BYTES)
            self.assertEqual(evidence["range_resume_bytes"], resume_bytes)
            self.assertEqual(part_path.read_bytes(), data)

    def test_cross_provider_resumed_prefix_final_hash_mismatch_clears_checkpoint(self):
        good = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES * 2)
        poisoned_prefix = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="cross-provider-integrity",
            ordinal=0,
            offset=0,
            length=len(good),
            provider_id="provider-a",
            alternate_provider_ids=("provider-b",),
            sha256=sha256(good),
        )
        provider_b = Provider(
            provider_id="provider-b",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://127.0.0.1:1/file",
                    path_type="lan",
                    transport_security="loopback",
                    candidate_index=0,
                    transport_mode="loopback",
                ),
            ),
        )
        with TemporaryDirectory() as tmp:
            part_path = Path(tmp) / "payload.part"
            checkpoint = _Checkpoint(part_path, "e" * 64, len(good), [chunk])
            checkpoint.open()
            os.pwrite(checkpoint.fd, poisoned_prefix, 0)
            checkpoint.mark_partial(
                chunk,
                len(poisoned_prefix),
                sha256(poisoned_prefix),
            )

            def provider_b_fetch(_provider, *, start, length, **_kwargs):
                return (
                    good[start : start + length],
                    {"transport_mode": "loopback"},
                    1.0,
                )

            with patch(
                "app.agent.consumer_downloader._fetch_range_segment",
                side_effect=provider_b_fetch,
            ):
                with self.assertRaises(ChunkIntegrityError):
                    _download_range(
                        provider_b,
                        chunk,
                        destination_offset=0,
                        fd=checkpoint.fd,
                        token=None,
                        plan_id="plan-cross-provider-integrity",
                        consumer_id="consumer-a",
                        total_bytes=len(good),
                        timeout=60,
                        token_resolver=lambda _provider_id: "renewed",
                        resume_bytes=checkpoint.partial_bytes(chunk),
                    )
            checkpoint.clear_partial(chunk)
            self.assertEqual(checkpoint.partial_bytes(chunk), 0)
            durable = json.loads(checkpoint.path.read_text(encoding="utf-8"))
            self.assertEqual(durable["partial"], {})
            checkpoint.close(flush=False)

    def test_partial_file_symlink_is_rejected_without_touching_target(self):
        data = b"symlink-safe-download"
        server, thread, _, endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=len(data),
                strategy="single_provider",
            )
            with TemporaryDirectory() as tmp:
                output_dir = Path(tmp)
                victim = output_dir / "victim.txt"
                victim.write_bytes(b"do-not-overwrite")
                output_name = plan["content_hash"].replace(":", "_")
                _part_path(
                    output_dir / output_name,
                    plan,
                    resumable=True,
                ).symlink_to(victim)

                with self.assertRaises(OSError):
                    download_from_plan(plan, output_dir)
                self.assertEqual(victim.read_bytes(), b"do-not-overwrite")
        finally:
            stop_server(server, thread)

    def test_cancellation_does_not_start_queued_chunks(self):
        data = b"cancel-bounded-queue-" * 256
        server, thread, state, endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                length=len(data) - 1,
                chunk_size=len(data) // 4,
            )
            plan["parallelism"] = 1
            stopped = threading.Event()

            def progress(event: dict) -> None:
                if event["status"] == "completed":
                    stopped.set()

            def ensure_running() -> None:
                if stopped.is_set():
                    raise RuntimeError("download plan is cancelled")

            with TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(DownloadInterrupted, "cancelled"):
                    download_from_plan(
                        plan,
                        Path(tmp),
                        progress_callback=progress,
                        continue_callback=ensure_running,
                    )
                checkpoint_path = next(Path(tmp).glob("*.checkpoint.json"))
                checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                self.assertEqual(len(checkpoint["completed"]), 1)
            self.assertEqual(len(state.records), 1)
        finally:
            stop_server(server, thread)

    def test_full_hash_mismatch_never_emits_completed_progress(self):
        expected = b"expected-full-file" * 64
        corrupt = b"corrupted-full-fil" * 64
        self.assertEqual(len(expected), len(corrupt))
        server, thread, _, endpoint = start_data_server(corrupt)
        try:
            plan = chunk_plan(expected, endpoint, chunk_size=len(expected) // 2)
            chunks = json.loads(plan["chunks_json"])
            for chunk in chunks:
                chunk["sha256"] = None
            plan["chunks_json"] = json.dumps(chunks)
            events: list[dict] = []
            with TemporaryDirectory() as tmp:
                output_dir = Path(tmp)
                with self.assertRaisesRegex(DownloadError, "assembled file SHA-256"):
                    download_from_plan(plan, output_dir, progress_callback=events.append)
                self.assertEqual(events, [])
                self.assertEqual(list(output_dir.iterdir()), [])
        finally:
            stop_server(server, thread)

    def test_small_single_provider_chunk_plan_uses_scoped_plain_get(self):
        data = b"small-direct-payload"
        server, thread, state, endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=len(data),
                strategy="single_provider",
            )
            with TemporaryDirectory() as tmp:
                result = download_from_plan(plan, Path(tmp))
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                self.assertTrue(result["full_hash_verified"])
            self.assertEqual(len(state.records), 1)
            self.assertIsNone(state.records[0]["range"])
            self.assertEqual(state.records[0]["authorization"], "Bearer primary-token")
            self.assertEqual(state.records[0]["plan_id"], "plan-unit")
            self.assertEqual(state.records[0]["consumer_id"], "consumer-unit")
        finally:
            stop_server(server, thread)

    def test_dynamic_small_file_uses_renewable_adaptive_ranges(self):
        data = os.urandom(1024 * 1024)
        server, thread, state, endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=len(data),
                strategy="single_provider",
            )
            issued = 0

            def token_resolver(_provider_id: str) -> str:
                nonlocal issued
                issued += 1
                return f"small-renewable-token-{issued}"

            with TemporaryDirectory() as tmp:
                result = download_from_plan(
                    plan,
                    Path(tmp),
                    token_resolver=token_resolver,
                )
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                self.assertTrue(result["full_hash_verified"])
                self.assertTrue(
                    result["endpoints_used"]["chunk-0"]["adaptive_range_segments"]
                )
            self.assertGreaterEqual(len(state.records), 1)
            self.assertTrue(all(record["range"] is not None for record in state.records))
            self.assertTrue(
                all(record["authorization"] for record in state.records)
            )
        finally:
            stop_server(server, thread)

    def test_large_chunk_renews_token_across_adaptive_ranges(self):
        data = os.urandom(MAX_ADAPTIVE_RANGE_BYTES + 3 * 1024 * 1024)
        server, thread, state, endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=len(data),
                strategy="single_provider_range",
            )
            issued = 0
            lock = threading.Lock()

            def token_resolver(_provider_id: str) -> str:
                nonlocal issued
                with lock:
                    issued += 1
                    return f"short-token-{issued}"

            with TemporaryDirectory() as tmp:
                result = download_from_plan(
                    plan,
                    Path(tmp),
                    token_resolver=token_resolver,
                )
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                evidence = result["endpoints_used"]["chunk-0"]
                self.assertTrue(evidence["adaptive_range_segments"])
                self.assertGreaterEqual(evidence["range_request_count"], 2)
                self.assertEqual(evidence["range_retry_count"], 0)

            requested_ranges = [record["range"] for record in state.records]
            self.assertGreaterEqual(len(requested_ranges), 2)
            self.assertTrue(all(value is not None for value in requested_ranges))
            self.assertTrue(
                all(
                    int(value.split("-")[1])
                    - int(value.removeprefix("bytes=").split("-")[0])
                    + 1
                    <= MAX_ADAPTIVE_RANGE_BYTES
                    for value in requested_ranges
                )
            )
            authorizations = [record["authorization"] for record in state.records]
            self.assertEqual(len(authorizations), len(set(authorizations)))
        finally:
            stop_server(server, thread)

    def test_adaptive_range_shrinks_and_retries_after_short_response(self):
        data = os.urandom(MAX_ADAPTIVE_RANGE_BYTES + 1024 * 1024)
        first_range = f"bytes=0-{INITIAL_ADAPTIVE_RANGE_BYTES - 1}"
        server, thread, state, endpoint = start_data_server(
            data,
            short_once={first_range},
        )
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=len(data),
                strategy="single_provider_range",
            )
            issued = 0

            def token_resolver(_provider_id: str) -> str:
                nonlocal issued
                issued += 1
                return f"retry-token-{issued}"

            with TemporaryDirectory() as tmp:
                result = download_from_plan(
                    plan,
                    Path(tmp),
                    token_resolver=token_resolver,
                )
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
                evidence = result["endpoints_used"]["chunk-0"]
                self.assertEqual(evidence["range_retry_count"], 1)
                self.assertGreaterEqual(evidence["range_request_count"], 3)
            self.assertEqual(state.counts[first_range], 1)
            self.assertEqual(
                state.records[1]["range"],
                f"bytes=0-{INITIAL_ADAPTIVE_RANGE_BYTES // 2 - 1}",
            )
            self.assertNotEqual(
                state.records[0]["authorization"],
                state.records[1]["authorization"],
            )
        finally:
            stop_server(server, thread)

    def test_adaptive_range_reaches_64k_floor_before_failing_over(self):
        data = os.urandom(MAX_ADAPTIVE_RANGE_BYTES + MIN_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="large-floor",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://127.0.0.1:1/file",
                    path_type="lan",
                    transport_security="loopback",
                    candidate_index=0,
                    transport_mode="loopback",
                ),
            ),
        )
        attempted_lengths: list[int] = []

        def fetch(_provider, *, start, length, **_kwargs):
            attempted_lengths.append(length)
            if length > MIN_ADAPTIVE_RANGE_BYTES:
                raise RangeResponseError("simulated token expiry", retryable=True)
            return (
                data[start : start + length],
                {"transport_mode": "loopback"},
                ADAPTIVE_RANGE_TARGET_SECONDS,
            )

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=fetch,
                ), patch("app.agent.consumer_downloader._wait_for_range_retry"):
                    received, evidence = _download_range(
                        provider,
                        chunk,
                        destination_offset=0,
                        fd=descriptor,
                        token="initial",
                        plan_id="plan-floor",
                        consumer_id="consumer-a",
                        total_bytes=len(data),
                        timeout=60,
                        token_resolver=lambda _provider_id: "renewed",
                    )
            finally:
                os.close(descriptor)
            self.assertEqual(destination.read_bytes(), data)
        self.assertEqual(received, len(data))
        self.assertEqual(
            attempted_lengths[:3],
            [
                256 * 1024,
                128 * 1024,
                64 * 1024,
            ],
        )
        self.assertEqual(evidence["range_retry_count"], 2)

    def test_adaptive_range_retries_only_transient_localapi_dial_failures(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="transient-localapi",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        attempts = 0

        def fetch(_provider, *, start, length, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TailscaleLocalAPIError(
                    "localapi_timeout",
                    "simulated transient dial timeout",
                )
            return (
                data[start : start + length],
                {"transport_mode": "tailscale_localapi"},
                8.0,
            )

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=fetch,
                ), patch(
                    "app.agent.consumer_downloader._wait_for_range_retry"
                ) as retry_wait:
                    received, evidence = _download_range(
                        provider,
                        chunk,
                        destination_offset=0,
                        fd=descriptor,
                        token="initial",
                        plan_id="plan-transient-localapi",
                        consumer_id="consumer-a",
                        total_bytes=len(data),
                        timeout=60,
                        token_resolver=lambda _provider_id: "renewed",
                    )
            finally:
                os.close(descriptor)
            self.assertEqual(destination.read_bytes(), data)
        self.assertEqual(received, len(data))
        self.assertEqual(attempts, 3)
        self.assertEqual(evidence["range_retry_count"], 1)
        self.assertEqual(retry_wait.call_count, 1)

    def test_adaptive_retry_releases_request_slot_before_backoff(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="release-before-backoff",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        limiter = threading.BoundedSemaphore(1)

        def verify_released(*_args, **_kwargs):
            self.assertTrue(limiter.acquire(blocking=False))
            limiter.release()
            raise DownloadInterrupted("stop after observing released slot")

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=TailscaleLocalAPIError(
                        "localapi_timeout",
                        "simulated transient timeout",
                    ),
                ), patch(
                    "app.agent.consumer_downloader._wait_for_range_retry",
                    side_effect=verify_released,
                ):
                    with self.assertRaisesRegex(DownloadInterrupted, "released slot"):
                        _download_range(
                            provider,
                            chunk,
                            destination_offset=0,
                            fd=descriptor,
                            token=None,
                            plan_id="plan-release-before-backoff",
                            consumer_id="consumer-a",
                            total_bytes=len(data),
                            timeout=60,
                            token_resolver=lambda _provider_id: "renewed",
                            request_limiter=limiter,
                            request_limit=1,
                        )
            finally:
                os.close(descriptor)

    def test_adaptive_range_hard_deadline_is_rechecked_after_token_refresh(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="hard-deadline",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://127.0.0.1:1/file",
                    path_type="lan",
                    transport_security="loopback",
                    candidate_index=0,
                    transport_mode="loopback",
                ),
            ),
        )

        def slow_token(_provider_id: str) -> str:
            time.sleep(0.02)
            return "too-late"

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader.MAX_ADAPTIVE_RANGE_RETRY_ELAPSED_SECONDS",
                    0.01,
                ), patch(
                    "app.agent.consumer_downloader._fetch_range_segment"
                ) as fetch:
                    with self.assertRaisesRegex(RangeResponseError, "deadline"):
                        _download_range(
                            provider,
                            chunk,
                            destination_offset=0,
                            fd=descriptor,
                            token=None,
                            plan_id="plan-hard-deadline",
                            consumer_id="consumer-a",
                            total_bytes=len(data),
                            timeout=60,
                            token_resolver=slow_token,
                        )
                fetch.assert_not_called()
            finally:
                os.close(descriptor)

    def test_adaptive_range_passes_only_remaining_deadline_to_provider(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="remaining-timeout",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://127.0.0.1:1/file",
                    path_type="lan",
                    transport_security="loopback",
                    candidate_index=0,
                    transport_mode="loopback",
                ),
            ),
        )
        observed: dict[str, float] = {}

        def fetch(_provider, *, start, length, timeout, hard_deadline, **_kwargs):
            observed["timeout"] = timeout
            observed["remaining"] = hard_deadline - time.monotonic()
            return (
                data[start : start + length],
                {"transport_mode": "loopback"},
                1.0,
            )

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader.MAX_ADAPTIVE_RANGE_RETRY_ELAPSED_SECONDS",
                    0.1,
                ), patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=fetch,
                ):
                    _download_range(
                        provider,
                        chunk,
                        destination_offset=0,
                        fd=descriptor,
                        token=None,
                        plan_id="plan-remaining-timeout",
                        consumer_id="consumer-a",
                        total_bytes=len(data),
                        timeout=60,
                        token_resolver=lambda _provider_id: "renewed",
                    )
            finally:
                os.close(descriptor)
        self.assertGreater(observed["timeout"], 0)
        self.assertLessEqual(observed["timeout"], 0.1)
        self.assertLessEqual(observed["timeout"], observed["remaining"] + 0.01)

    def test_adaptive_range_does_not_retry_localapi_identity_failure(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="identity-failure",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=TailscaleLocalAPIError(
                        "dial_identity_mismatch",
                        "simulated identity mismatch",
                    ),
                ) as fetch:
                    with self.assertRaises(TailscaleLocalAPIError) as raised:
                        _download_range(
                            provider,
                            chunk,
                            destination_offset=0,
                            fd=descriptor,
                            token="initial",
                            plan_id="plan-identity-failure",
                            consumer_id="consumer-a",
                            total_bytes=len(data),
                            timeout=60,
                            token_resolver=lambda _provider_id: "renewed",
                        )
                self.assertEqual(raised.exception.code, "dial_identity_mismatch")
                self.assertEqual(fetch.call_count, 1)
            finally:
                os.close(descriptor)

    def test_adaptive_range_does_not_retry_generic_localapi_dial_rejection(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="dial-rejected",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=TailscaleLocalAPIError(
                        "dial_rejected",
                        "generic LocalAPI rejection is not classified as transient",
                    ),
                ) as fetch, patch(
                    "app.agent.consumer_downloader._wait_for_range_retry"
                ) as retry_wait:
                    with self.assertRaises(TailscaleLocalAPIError) as raised:
                        _download_range(
                            provider,
                            chunk,
                            destination_offset=0,
                            fd=descriptor,
                            token=None,
                            plan_id="plan-dial-rejected",
                            consumer_id="consumer-a",
                            total_bytes=len(data),
                            timeout=60,
                            token_resolver=lambda _provider_id: "renewed",
                        )
                self.assertEqual(raised.exception.code, "dial_rejected")
                self.assertEqual(fetch.call_count, 1)
                retry_wait.assert_not_called()
            finally:
                os.close(descriptor)

    def test_adaptive_range_does_not_retry_provider_protocol_mismatch(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES)
        chunk = Chunk(
            chunk_id="protocol-failure",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://127.0.0.1:1/file",
                    path_type="lan",
                    transport_security="loopback",
                    candidate_index=0,
                    transport_mode="loopback",
                ),
            ),
        )
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=RangeResponseError(
                        "provider Content-Range does not match the requested segment"
                    ),
                ) as fetch, patch(
                    "app.agent.consumer_downloader._wait_for_range_retry"
                ) as retry_wait:
                    with self.assertRaisesRegex(RangeResponseError, "Content-Range"):
                        _download_range(
                            provider,
                            chunk,
                            destination_offset=0,
                            fd=descriptor,
                            token="initial",
                            plan_id="plan-protocol-failure",
                            consumer_id="consumer-a",
                            total_bytes=len(data),
                            timeout=60,
                            token_resolver=lambda _provider_id: "renewed",
                        )
                self.assertEqual(fetch.call_count, 1)
                retry_wait.assert_not_called()
            finally:
                os.close(descriptor)

    def test_localapi_request_limiter_bounds_parallel_ranges_per_provider(self):
        data = os.urandom(INITIAL_ADAPTIVE_RANGE_BYTES * 2)
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        chunks = [
            Chunk(
                chunk_id=f"limited-{ordinal}",
                ordinal=ordinal,
                offset=offset,
                length=INITIAL_ADAPTIVE_RANGE_BYTES,
                provider_id="provider-a",
                alternate_provider_ids=(),
                sha256=sha256(data[offset : offset + INITIAL_ADAPTIVE_RANGE_BYTES]),
            )
            for ordinal, offset in enumerate(
                (0, INITIAL_ADAPTIVE_RANGE_BYTES)
            )
        ]
        limiter = threading.BoundedSemaphore(1)
        provider_limiter = threading.BoundedSemaphore(2)
        state_lock = threading.Lock()
        active = 0
        max_active = 0

        def fetch(_provider, *, start, length, **_kwargs):
            nonlocal active, max_active
            with state_lock:
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(0.05)
                return (
                    data[start : start + length],
                    {"transport_mode": "tailscale_localapi"},
                    1.0,
                )
            finally:
                with state_lock:
                    active -= 1

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._fetch_range_segment",
                    side_effect=fetch,
                ):
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                        futures = [
                            executor.submit(
                                _download_range,
                                provider,
                                chunk,
                                destination_offset=chunk.offset,
                                fd=descriptor,
                                token="initial",
                                plan_id="plan-limited",
                                consumer_id="consumer-a",
                                total_bytes=len(data),
                                timeout=60,
                                token_resolver=lambda _provider_id: "renewed",
                                provider_limiter=provider_limiter,
                                provider_limit=2,
                                request_limiter=limiter,
                                request_limit=1,
                            )
                            for chunk in chunks
                        ]
                        results = [future.result() for future in futures]
            finally:
                os.close(descriptor)
            self.assertEqual(destination.read_bytes(), data)
        self.assertEqual(max_active, 1)
        self.assertTrue(
            all(evidence["localapi_request_limit"] == 1 for _, evidence in results)
        )
        self.assertTrue(
            all(evidence["provider_parallelism_cap"] == 2 for _, evidence in results)
        )

    def test_provider_limiter_resolves_token_only_after_generic_slot(self):
        data = os.urandom(MIN_ADAPTIVE_RANGE_BYTES)
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="https://provider.example/file",
                    path_type="public",
                    transport_security="tls",
                    candidate_index=0,
                    transport_mode="https",
                ),
            ),
            parallelism_cap=1,
        )
        chunk = Chunk(
            chunk_id="https-provider-limited",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        provider_limiter = threading.BoundedSemaphore(1)
        self.assertTrue(provider_limiter.acquire(blocking=False))
        token_called = threading.Event()

        def token_resolver(_provider_id: str) -> str:
            token_called.set()
            return "inside-provider-slot"

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with patch(
                    "app.agent.consumer_downloader._open_candidate_request",
                    side_effect=RangeResponseError("stop after token resolution"),
                ):
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(
                            _download_range,
                            provider,
                            chunk,
                            destination_offset=0,
                            fd=descriptor,
                            token=None,
                            plan_id="plan-https-provider-limited",
                            consumer_id="consumer-a",
                            total_bytes=len(data),
                            timeout=1,
                            token_resolver=token_resolver,
                            provider_limiter=provider_limiter,
                            provider_limit=1,
                        )
                        time.sleep(0.05)
                        self.assertFalse(token_called.is_set())
                        provider_limiter.release()
                        with self.assertRaisesRegex(
                            RangeResponseError,
                            "stop after token resolution",
                        ):
                            future.result(timeout=2)
            finally:
                os.close(descriptor)
        self.assertTrue(token_called.is_set())

    def test_localapi_limiter_covers_nonadaptive_range_and_resolves_token_inside_slot(self):
        data = os.urandom(MIN_ADAPTIVE_RANGE_BYTES)
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        chunk = Chunk(
            chunk_id="small-limited",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        limiter = threading.BoundedSemaphore(1)
        self.assertTrue(limiter.acquire(blocking=False))
        token_called = threading.Event()

        def token_resolver(_provider_id: str) -> str:
            token_called.set()
            return "inside-slot"

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(
                        _download_range,
                        provider,
                        chunk,
                        destination_offset=0,
                        fd=descriptor,
                        token=None,
                        plan_id="plan-small-limited",
                        consumer_id="consumer-a",
                        total_bytes=len(data),
                        timeout=1,
                        token_resolver=token_resolver,
                        request_limiter=limiter,
                        request_limit=1,
                    )
                    time.sleep(0.05)
                    self.assertFalse(token_called.is_set())
                    future.cancel()
                    limiter.release()
                    with self.assertRaises(Exception):
                        future.result()
            finally:
                os.close(descriptor)
        self.assertTrue(token_called.is_set())

    def test_localapi_limiter_covers_nonadaptive_range_without_token_resolver(self):
        data = os.urandom(MIN_ADAPTIVE_RANGE_BYTES)
        provider = Provider(
            provider_id="provider-a",
            endpoint_candidates=(
                EndpointCandidate(
                    url="http://100.96.0.2:18080/file",
                    path_type="overlay",
                    transport_security="wireguard",
                    candidate_index=0,
                    transport_mode="tailscale_localapi",
                    overlay_provider="headscale",
                    expected_provider_peer_id="2",
                    expected_consumer_peer_id="4",
                    expected_address="100.96.0.2",
                ),
            ),
        )
        chunk = Chunk(
            chunk_id="small-static-token",
            ordinal=0,
            offset=0,
            length=len(data),
            provider_id="provider-a",
            alternate_provider_ids=(),
            sha256=sha256(data),
        )
        limiter = threading.BoundedSemaphore(1)
        self.assertTrue(limiter.acquire(blocking=False))
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "partial"
            descriptor = os.open(destination, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, len(data))
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(
                        _download_range,
                        provider,
                        chunk,
                        destination_offset=0,
                        fd=descriptor,
                        token="static-token",
                        plan_id="plan-small-static-token",
                        consumer_id="consumer-a",
                        total_bytes=len(data),
                        timeout=1,
                        token_resolver=None,
                        request_limiter=limiter,
                        request_limit=1,
                    )
                    time.sleep(0.05)
                    self.assertFalse(future.done())
                    limiter.release()
                    with self.assertRaises(Exception):
                        future.result()
            finally:
                os.close(descriptor)

    def test_endpoint_candidates_reject_redirect_and_emit_redacted_selection_evidence(self):
        data = b"endpoint-selection" * 128
        good_server, good_thread, good_state, good_endpoint = start_data_server(data)
        redirected_requests: list[str] = []
        attacker_requests: list[str] = []

        class AttackerHandler(BaseHTTPRequestHandler):
            def do_HEAD(self) -> None:
                attacker_requests.append(self.path)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        attacker = ThreadingHTTPServer(("127.0.0.1", 0), AttackerHandler)
        attacker_thread = threading.Thread(target=attacker.serve_forever, daemon=True)
        attacker_thread.start()
        attacker_url = f"http://127.0.0.1:{attacker.server_address[1]}/stolen"

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_HEAD(self) -> None:
                redirected_requests.append(self.headers.get("Authorization") or "")
                self.send_response(HTTPStatus.TEMPORARY_REDIRECT)
                self.send_header("Location", attacker_url)
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        redirect = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        redirect_thread = threading.Thread(target=redirect.serve_forever, daemon=True)
        redirect_thread.start()
        redirect_url = f"http://127.0.0.1:{redirect.server_address[1]}/provider"
        try:
            plan = chunk_plan(data, good_endpoint, chunk_size=len(data), strategy="single_provider")
            providers = json.loads(plan["selected_providers_json"])
            providers[0]["endpoint_candidates"] = [
                {"url": redirect_url, "path_type": "public"},
                {"url": good_endpoint, "path_type": "overlay"},
            ]
            providers[0]["endpoint"] = good_endpoint
            plan["selected_providers_json"] = json.dumps(providers)
            with TemporaryDirectory() as tmp:
                result = download_from_plan(plan, Path(tmp))
                metadata_json = report_payload(result)["metadata_json"]
                metadata = json.loads(metadata_json)
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)
            self.assertEqual(redirected_requests, ["Bearer primary-token"])
            self.assertEqual(attacker_requests, [])
            self.assertEqual(len(good_state.records), 1)
            self.assertEqual(metadata["endpoints_used"]["chunk-0"]["path_type"], "unknown")
            self.assertEqual(
                [item["result"] for item in metadata["endpoint_evidence"]],
                ["rejected", "validated"],
            )
            self.assertNotIn(redirect_url, metadata_json)
            self.assertNotIn(good_endpoint, metadata_json)
            self.assertNotIn("primary-token", metadata_json)
        finally:
            stop_server(redirect, redirect_thread)
            stop_server(attacker, attacker_thread)
            stop_server(good_server, good_thread)

    def test_same_provider_falls_back_between_endpoints_without_provider_failure(self):
        data = b"same-provider-endpoint-fallback" * 64
        byte_range = f"bytes=0-{len(data) - 1}"
        bad_server, bad_thread, bad_state, bad_endpoint = start_data_server(
            data,
            fail_once={byte_range},
        )
        good_server, good_thread, good_state, good_endpoint = start_data_server(data)
        try:
            plan = chunk_plan(
                data,
                bad_endpoint,
                chunk_size=len(data),
                strategy="single_provider_range",
            )
            providers = json.loads(plan["selected_providers_json"])
            providers[0]["endpoint_candidates"] = [
                {"url": bad_endpoint, "path_type": "overlay"},
                {"url": good_endpoint, "path_type": "public"},
            ]
            plan["selected_providers_json"] = json.dumps(providers)
            events: list[dict] = []

            with TemporaryDirectory() as tmp:
                result = download_from_plan(
                    plan,
                    Path(tmp),
                    progress_callback=events.append,
                )
                self.assertEqual(Path(result["output_path"]).read_bytes(), data)

            self.assertEqual(len(bad_state.records), 1)
            self.assertEqual(len(good_state.records), 1)
            self.assertEqual(
                [(event["attempt_scope"], event["status"]) for event in events],
                [("endpoint", "failed"), ("chunk", "completed")],
            )
            self.assertEqual(events[0]["attempt_id"], events[1]["attempt_id"])
            self.assertEqual(events[0]["provider_id"], "consumer-unit")
            self.assertEqual(events[0]["bytes_completed"], 0)
            self.assertEqual(result["providers_failed"], [])
            self.assertEqual(result["providers_used"], {"chunk-0": "consumer-unit"})
        finally:
            stop_server(bad_server, bad_thread)
            stop_server(good_server, good_thread)

    def test_runtime_circuit_skips_a_failed_candidate_for_later_chunks(self):
        data = os.urandom(4096)
        chunk_size = len(data) // 2
        first_range = f"bytes=0-{chunk_size - 1}"
        bad_server, bad_thread, bad_state, bad_endpoint = start_data_server(
            data,
            fail_once={first_range},
        )
        good_server, good_thread, good_state, good_endpoint = start_data_server(data)
        try:
            reset_endpoint_failure_cache()
            plan = chunk_plan(
                data,
                bad_endpoint,
                chunk_size=chunk_size,
                strategy="single_provider_range",
            )
            plan["parallelism"] = 1
            providers = json.loads(plan["selected_providers_json"])
            providers[0]["endpoint_candidates"] = [
                {"url": bad_endpoint},
                {"url": good_endpoint},
            ]
            plan["selected_providers_json"] = json.dumps(providers)

            with TemporaryDirectory() as tmp:
                result = download_from_plan(plan, Path(tmp))

            self.assertTrue(result["full_hash_verified"])
            self.assertEqual(len(bad_state.records), 1)
            self.assertEqual(len(good_state.records), 2)
            self.assertEqual(
                [item["candidate_index"] for item in result["endpoint_failovers"]],
                [0],
            )
        finally:
            reset_endpoint_failure_cache()
            stop_server(bad_server, bad_thread)
            stop_server(good_server, good_thread)

    def test_urllib_provider_duplicate_content_length_fails_before_get(self):
        data = b"urllib-ambiguous-framing" * 32
        records: list[str] = []

        class AmbiguousHandler(BaseHTTPRequestHandler):
            def do_HEAD(self) -> None:
                records.append("HEAD")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()

            def do_GET(self) -> None:
                records.append("GET")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt: str, *args) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), AmbiguousHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/agent/files/test"
        try:
            plan = chunk_plan(
                data,
                endpoint,
                chunk_size=len(data),
                strategy="single_provider",
            )
            with TemporaryDirectory() as tmp:
                with self.assertRaises(DownloadError):
                    download_from_plan(plan, Path(tmp))
            self.assertEqual(records, ["HEAD"])
        finally:
            stop_server(server, thread)

    def test_endpoint_candidate_count_and_credential_urls_fail_closed(self):
        data = b"bounded"
        endpoint = "http://127.0.0.1:18080/file"
        plan = chunk_plan(data, endpoint, chunk_size=len(data), strategy="single_provider")
        providers = json.loads(plan["selected_providers_json"])
        providers[0].pop("endpoint")
        providers[0]["endpoint_candidates"] = [
            {"url": f"http://127.0.0.1:{18080 + index}/file", "path_type": "public"}
            for index in range(9)
        ]
        plan["selected_providers_json"] = json.dumps(providers)
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "too many"):
                download_from_plan(plan, Path(tmp))

        providers[0]["endpoint_candidates"] = [
            {"url": "https://user:secret@provider.invalid/file", "path_type": "public"}
        ]
        plan["selected_providers_json"] = json.dumps(providers)
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "unsafe or unencrypted HTTP endpoint"):
                download_from_plan(plan, Path(tmp))

    def test_cross_node_loopback_candidates_fail_closed(self):
        data = b"cross-node-loopback"
        for endpoint in (
            "http://127.0.0.1:18080/file",
            "http://[::1]:18080/file",
            "https://127.0.0.1/file",
            "https://[::1]/file",
            "https://localhost/file",
        ):
            with self.subTest(endpoint=endpoint):
                plan = chunk_plan(
                    data,
                    endpoint,
                    chunk_size=len(data),
                    provider_id="remote-provider",
                )
                with TemporaryDirectory() as tmp:
                    with self.assertRaisesRegex(
                        ValueError,
                        "unsafe or unencrypted HTTP endpoint",
                    ):
                        download_from_plan(plan, Path(tmp))


class ConsumerWorkerTests(unittest.TestCase):
    def test_request_json_preserves_credential_header_type(self):
        records: list[dict[str, str | None]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                records.append(
                    {
                        "node": self.headers.get("X-Node-Token"),
                        "api": self.headers.get("X-API-Key"),
                        "user_agent": self.headers.get("User-Agent"),
                    }
                )
                body = b"{}"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt: str, *args) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}/test"
        try:
            request_json("GET", url, node_token="node-secret")
            request_json("GET", url, api_key="legacy-secret")
        finally:
            stop_server(server, thread)
        self.assertEqual(
            records[0],
            {
                "node": "node-secret",
                "api": None,
                "user_agent": "VPSAggregation-DataPlane/0.2.0",
            },
        )
        self.assertEqual(
            records[1],
            {
                "node": None,
                "api": "legacy-secret",
                "user_agent": "VPSAggregation-DataPlane/0.2.0",
            },
        )

    def test_control_request_does_not_follow_redirect_or_forward_node_token(self):
        target_headers: list[str | None] = []

        class TargetHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                target_headers.append(self.headers.get("X-Node-Token"))
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, fmt: str, *args) -> None:
                return

        target = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()
        target_url = f"http://127.0.0.1:{target.server_address[1]}/capture"

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", target_url)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        redirect = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        redirect_thread = threading.Thread(target=redirect.serve_forever, daemon=True)
        redirect_thread.start()
        try:
            with self.assertRaisesRegex(WorkerError, "HTTP 302"):
                request_json(
                    "GET",
                    f"http://127.0.0.1:{redirect.server_address[1]}/redirect",
                    node_token="node-secret",
                )
            self.assertEqual(target_headers, [])
        finally:
            stop_server(redirect, redirect_thread)
            stop_server(target, target_thread)

    def test_control_request_rejects_cleartext_remote_endpoint(self):
        with self.assertRaisesRegex(WorkerError, "HTTPS outside loopback"):
            request_json(
                "GET",
                "http://control.example.invalid/api/transfers",
                node_token="node-secret",
            )

    def test_lease_refresh_replaces_provider_token(self):
        initial = {
            "plan_id": "plan-lease",
            "auth_tokens_json": json.dumps({"provider": {"token": "old"}}),
        }
        refreshed = {
            **initial,
            "claimed_by": "worker",
            "auth_tokens_json": json.dumps({"provider": {"token": "new"}}),
        }
        lease = _Lease(
            initial,
            control_url="http://control.invalid",
            worker_id="worker",
            node_token="node-token",
            api_key=None,
            lease_seconds=60,
            timeout=1,
        )
        lease.last_refresh -= 31
        with patch("app.agent.consumer_worker.claim_plan", return_value=refreshed) as claim:
            self.assertEqual(lease.token("provider"), "new")
        claim.assert_called_once()
        self.assertEqual(lease.plan["auth_tokens_json"], refreshed["auth_tokens_json"])

    def test_long_plan_lease_still_refreshes_short_lived_provider_token(self):
        initial = {
            "plan_id": "plan-long-lease",
            "auth_tokens_json": json.dumps(
                {
                    "provider": {
                        "token": "expired",
                        "expires_at": "1970-01-01T00:00:01+00:00",
                    }
                }
            ),
        }
        refreshed = {
            **initial,
            "claimed_by": "worker",
            "auth_tokens_json": json.dumps(
                {
                    "provider": {
                        "token": "renewed",
                        "expires_at": "2999-01-01T00:00:00+00:00",
                    }
                }
            ),
        }
        lease = _Lease(
            initial,
            control_url="http://control.invalid",
            worker_id="worker",
            node_token="node-token",
            api_key=None,
            lease_seconds=900,
            timeout=1,
        )
        self.assertEqual(lease.refresh_interval, 20.0)
        with patch("app.agent.consumer_worker.claim_plan", return_value=refreshed) as claim:
            self.assertEqual(lease.token("provider"), "renewed")
        claim.assert_called_once()

    def test_token_refresh_preserves_localapi_dial_and_segment_budget(self):
        expires_at = datetime.fromtimestamp(
            time.time() + 44,
            tz=timezone.utc,
        ).isoformat()
        initial = {
            "plan_id": "plan-derp-token-budget",
            "auth_tokens_json": json.dumps(
                {"provider": {"token": "nearly-expired", "expires_at": expires_at}}
            ),
        }
        refreshed = {
            **initial,
            "claimed_by": "worker",
            "auth_tokens_json": json.dumps(
                {
                    "provider": {
                        "token": "renewed",
                        "expires_at": "2999-01-01T00:00:00+00:00",
                    }
                }
            ),
        }
        lease = _Lease(
            initial,
            control_url="http://control.invalid",
            worker_id="worker",
            node_token="node-token",
            api_key=None,
            lease_seconds=60,
            timeout=1,
        )
        with patch("app.agent.consumer_worker.claim_plan", return_value=refreshed) as claim:
            self.assertEqual(lease.token("provider"), "renewed")
        claim.assert_called_once()

    def test_token_refresh_retries_transient_control_plane_failure(self):
        initial = {
            "plan_id": "plan-transient-refresh",
            "auth_tokens_json": json.dumps(
                {
                    "provider": {
                        "token": "expiring",
                        "expires_at": "1970-01-01T00:00:01+00:00",
                    }
                }
            ),
        }
        refreshed = {
            **initial,
            "claimed_by": "worker",
            "status": "running",
            "auth_tokens_json": json.dumps(
                {
                    "provider": {
                        "token": "renewed",
                        "expires_at": "2999-01-01T00:00:00+00:00",
                    }
                }
            ),
        }
        lease = _Lease(
            initial,
            control_url="http://control.invalid",
            worker_id="worker",
            node_token="node-token",
            api_key=None,
            lease_seconds=60,
            timeout=1,
        )
        transient = WorkerError(
            "control-plane POST failed: HTTP 500",
            status_code=500,
        )
        with patch(
            "app.agent.consumer_worker.claim_plan",
            side_effect=[transient, refreshed],
        ) as claim:
            with patch.object(lease._stop, "wait", return_value=False) as wait:
                self.assertEqual(lease.token("provider"), "renewed")
        self.assertEqual(claim.call_count, 2)
        wait.assert_called_once_with(0.25)
        self.assertIsNone(lease.last_error)

    def test_token_refresh_does_not_retry_authoritative_denial(self):
        initial = {
            "plan_id": "plan-denied-refresh",
            "auth_tokens_json": json.dumps(
                {
                    "provider": {
                        "token": "expiring",
                        "expires_at": "1970-01-01T00:00:01+00:00",
                    }
                }
            ),
        }
        lease = _Lease(
            initial,
            control_url="http://control.invalid",
            worker_id="worker",
            node_token="node-token",
            api_key=None,
            lease_seconds=60,
            timeout=1,
        )
        denied = WorkerError(
            "control-plane POST failed: HTTP 403",
            status_code=403,
        )
        with patch(
            "app.agent.consumer_worker.claim_plan",
            side_effect=denied,
        ) as claim:
            with patch.object(lease._stop, "wait", return_value=False) as wait:
                with self.assertRaises(WorkerError) as raised:
                    lease.token("provider")
        self.assertIs(raised.exception, denied)
        self.assertEqual(claim.call_count, 1)
        wait.assert_not_called()

    def test_lease_probe_stops_paused_plan(self):
        initial = {
            "plan_id": "plan-paused",
            "status": "running",
            "claimed_by": "worker",
        }
        lease = _Lease(
            initial,
            control_url="http://control.invalid",
            worker_id="worker",
            node_token="node-token",
            api_key=None,
            lease_seconds=60,
            timeout=1,
        )
        observed = {**initial, "status": "paused", "claimed_by": "worker"}
        with patch("app.agent.consumer_worker.get_plan", return_value=observed):
            with self.assertRaisesRegex(WorkerError, "paused"):
                lease.probe()
        self.assertEqual(lease.interrupted_status, "paused")
        with self.assertRaisesRegex(WorkerError, "paused"):
            lease.ensure_current()


if __name__ == "__main__":
    unittest.main()
