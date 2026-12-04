from __future__ import annotations

import concurrent.futures
import hashlib
import json
import socket
import threading
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent import consumer_downloader as consumer
from app.agent.tailscale_localapi import (
    TailscaleDialStream,
    TailscaleLocalAPIError,
)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _overlay_candidate(
    *,
    address: str = "100.96.0.2",
    provider_peer_id: str = "2",
    consumer_peer_id: str = "4",
) -> dict[str, str]:
    return {
        "url": f"http://{address}:18080/agent/files/sha256:test",
        "transport_mode": "tailscale_localapi",
        "overlay_provider": "headscale",
        "expected_provider_peer_id": provider_peer_id,
        "expected_consumer_peer_id": consumer_peer_id,
        "expected_address": address,
    }


def _plan(data: bytes, *, chunk_size: int, strategy: str) -> dict[str, Any]:
    candidate = _overlay_candidate()
    chunks = []
    for ordinal, offset in enumerate(range(0, len(data), chunk_size)):
        payload = data[offset : offset + chunk_size]
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": offset,
                "length": len(payload),
                "provider_id": "provider-a",
                "alternate_provider_ids": [],
                "sha256": _sha256(payload),
            }
        )
    return {
        "plan_id": "plan-localapi",
        "consumer_id": "consumer-a",
        "content_hash": f"sha256:{_sha256(data)}",
        "strategy": strategy,
        "selected_providers_json": json.dumps(
            [
                {
                    "provider_id": "provider-a",
                    "endpoint": candidate["url"],
                    "endpoint_candidates": [candidate],
                }
            ]
        ),
        "chunks_json": json.dumps(chunks),
        "auth_tokens_json": json.dumps(
            {"provider-a": {"token": "overlay-transfer-secret"}}
        ),
        "total_bytes": len(data),
        "requested_offset": 0,
        "requested_length": len(data),
        "parallelism": 4,
    }


def _read_headers(connection: socket.socket) -> bytes:
    request = bytearray()
    while b"\r\n\r\n" not in request:
        block = connection.recv(4096)
        if not block:
            break
        request.extend(block)
        if len(request) > 32 * 1024:
            raise AssertionError("provider request exceeded its header bound")
    return bytes(request)


def _parse_request(value: bytes) -> tuple[str, str, dict[str, str]]:
    head, separator, _body = value.partition(b"\r\n\r\n")
    if not separator:
        raise AssertionError("provider request was truncated")
    lines = head.decode("ascii").split("\r\n")
    method, target, version = lines[0].split(" ", 2)
    if version != "HTTP/1.1":
        raise AssertionError("provider request did not use HTTP/1.1")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, raw_value = line.split(":", 1)
        headers[name.lower()] = raw_value.strip()
    return method, target, headers


class FakeUpgradedLocalAPI:
    """Return socketpair streams as if LocalAPI had completed a ts-dial 101."""

    def __init__(
        self,
        data: bytes,
        *,
        fail_code: str | None = None,
        extra_response_headers: tuple[str, ...] = (),
    ) -> None:
        self.data = data
        self.fail_code = fail_code
        self.extra_response_headers = extra_response_headers
        self.dial_calls: list[dict[str, Any]] = []
        self.records: list[dict[str, Any]] = []
        self.errors: list[BaseException] = []
        self.threads: list[threading.Thread] = []
        self.lock = threading.Lock()

    def __call__(self, *, timeout: float) -> "FakeUpgradedLocalAPI":
        assert 0 < timeout <= 30
        return self

    def dial_peer(
        self,
        address: str,
        port: int,
        *,
        expected_peer_id: str,
        expected_self_peer_id: str,
    ) -> TailscaleDialStream:
        call = {
            "address": address,
            "port": port,
            "expected_peer_id": expected_peer_id,
            "expected_self_peer_id": expected_self_peer_id,
        }
        with self.lock:
            self.dial_calls.append(call)
        if self.fail_code:
            raise TailscaleLocalAPIError(self.fail_code, "simulated fail-closed LocalAPI")

        client, provider = socket.socketpair()
        client.settimeout(2)
        provider.settimeout(2)
        reader = client.makefile("rb", buffering=8192)
        thread = threading.Thread(
            target=self._serve_provider,
            args=(provider,),
            daemon=True,
        )
        self.threads.append(thread)
        thread.start()
        return TailscaleDialStream(
            client,
            reader,
            peer_id=expected_peer_id,
            peer_address=address,
            self_peer_id=expected_self_peer_id,
        )

    def _serve_provider(self, connection: socket.socket) -> None:
        try:
            method, target, headers = _parse_request(_read_headers(connection))
            range_header = headers.get("range")
            if range_header:
                start_raw, end_raw = range_header.removeprefix("bytes=").split("-", 1)
                start, end = int(start_raw), int(end_raw)
                payload = self.data[start : end + 1]
                status = "206 Partial Content"
                range_response = f"Content-Range: bytes {start}-{end}/{len(self.data)}\r\n"
            else:
                payload = self.data
                status = "200 OK"
                range_response = ""
            with self.lock:
                self.records.append(
                    {
                        "method": method,
                        "target": target,
                        "range": range_header,
                        "authorization": headers.get("authorization"),
                        "host": headers.get("host"),
                        "plan_id": headers.get("x-vpsagg-plan-id"),
                        "consumer_id": headers.get("x-vpsagg-consumer-id"),
                    }
                )
            response = (
                f"HTTP/1.1 {status}\r\n"
                f"Content-Length: {len(payload)}\r\n"
                f"{range_response}"
                "Content-Encoding: identity\r\n"
                + "".join(f"{header}\r\n" for header in self.extra_response_headers)
                + "Connection: close\r\n\r\n"
            ).encode("ascii")
            connection.sendall(response)
            if method == "GET":
                connection.sendall(payload)
        except BaseException as exc:  # pragma: no cover - surfaced by finish
            with self.lock:
                self.errors.append(exc)
        finally:
            connection.close()

    def finish(self) -> None:
        for thread in self.threads:
            thread.join(timeout=3)
            assert not thread.is_alive()
        if self.errors:
            raise self.errors[0]


def _forbid_urllib_overlay(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
    raise AssertionError("cleartext Overlay request attempted ordinary urllib/TCP")


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda value: value.pop("transport_mode"), "missing its LocalAPI identity contract"),
        (lambda value: value.update(transport_mode="direct"), "invalid transport_mode"),
        (lambda value: value.update(overlay_provider="tailscale"), "invalid overlay_provider"),
        (lambda value: value.update(expected_provider_peer_id="nodekey:2"), "expected_provider_peer_id"),
        (lambda value: value.update(expected_consumer_peer_id="02"), "expected_consumer_peer_id"),
        (lambda value: value.update(expected_address="100.96.0.3"), "does not match expected_address"),
        (lambda value: value.update(expected_address="10.0.0.2"), "invalid expected_address"),
    ],
)
def test_plain_overlay_candidate_requires_complete_authoritative_contract(
    mutate,
    message: str,
) -> None:  # noqa: ANN001
    value = _overlay_candidate()
    mutate(value)
    with pytest.raises(ValueError, match=message):
        consumer._endpoint_candidate(
            value,
            provider_id="provider-a",
            candidate_index=0,
            allow_loopback=False,
        )


def test_arbitrary_cgnat_url_without_localapi_proof_is_rejected() -> None:
    with pytest.raises(ValueError, match="missing its LocalAPI identity contract"):
        consumer._endpoint_candidate(
            "http://100.96.0.2:18080/agent/files/test",
            provider_id="provider-a",
            candidate_index=0,
            allow_loopback=False,
        )


def test_https_identity_snapshot_is_passive_and_never_selects_localapi() -> None:
    candidate = consumer._endpoint_candidate(
        {
            "url": "https://provider.example/agent/files/test",
            "overlay_provider": "headscale",
            "expected_provider_peer_id": "2",
            "expected_consumer_peer_id": "4",
        },
        provider_id="provider-a",
        candidate_index=0,
        allow_loopback=False,
    )
    assert candidate.transport_mode == "https"
    assert candidate.overlay_provider == "headscale"
    assert candidate.expected_provider_peer_id == "2"
    assert candidate.expected_address is None


def test_verified_localapi_head_and_get_carry_auth_only_on_upgraded_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"verified-localapi-direct-body" * 32
    plan = _plan(data, chunk_size=len(data), strategy="single_provider")
    fake = FakeUpgradedLocalAPI(data)
    monkeypatch.setattr(consumer, "TailscaleLocalAPI", fake)
    monkeypatch.setattr(consumer, "_open_provider_request", _forbid_urllib_overlay)

    result = consumer.download_from_plan(plan, tmp_path, timeout=2)
    fake.finish()

    assert Path(result["output_path"]).read_bytes() == data
    assert len(fake.dial_calls) == 2
    assert [record["method"] for record in fake.records] == ["HEAD", "GET"]
    assert all(
        record["authorization"] == "Bearer overlay-transfer-secret"
        for record in fake.records
    )
    assert all(record["host"] == "100.96.0.2:18080" for record in fake.records)
    assert all(record["plan_id"] == "plan-localapi" for record in fake.records)
    assert all(record["consumer_id"] == "consumer-a" for record in fake.records)
    assert all(
        call
        == {
            "address": "100.96.0.2",
            "port": 18080,
            "expected_peer_id": "2",
            "expected_self_peer_id": "4",
        }
        for call in fake.dial_calls
    )

    evidence = result["endpoint_evidence"][0]
    assert evidence["transport_mode"] == "tailscale_localapi"
    assert evidence["expected_provider_peer_id"] == "2"
    assert evidence["observed_provider_peer_id"] == "2"
    assert evidence["expected_consumer_peer_id"] == "4"
    assert evidence["observed_consumer_peer_id"] == "4"
    assert evidence["expected_address"] == "100.96.0.2"
    assert evidence["observed_address"] == "100.96.0.2"
    assert evidence["identity_verification"] == "pre_and_post_dial"
    used = result["endpoints_used"]["chunk-0"]
    assert used["transport_mode"] == "tailscale_localapi"
    assert used["observed_provider_peer_id"] == "2"
    serialized = json.dumps(result, sort_keys=True)
    assert "overlay-transfer-secret" not in serialized


def test_configured_localapi_socket_is_used_without_default_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"managed-synology-localapi" * 32
    plan = _plan(data, chunk_size=len(data), strategy="single_provider")
    fake = FakeUpgradedLocalAPI(data)
    sockets: list[str | None] = []

    def factory(socket_path: str | None = None, *, timeout: float):
        sockets.append(socket_path)
        return fake(timeout=timeout)

    monkeypatch.setenv("VPSAGG_TAILSCALE_SOCKET", "/run/vpsagg-overlay/tailscaled.sock")
    monkeypatch.setattr(consumer, "TailscaleLocalAPI", factory)
    monkeypatch.setattr(consumer, "_open_provider_request", _forbid_urllib_overlay)

    result = consumer.download_from_plan(plan, tmp_path, timeout=2)
    fake.finish()

    assert result["success"] is True
    assert sockets == [
        "/run/vpsagg-overlay/tailscaled.sock",
        "/run/vpsagg-overlay/tailscaled.sock",
    ]


def test_parallel_ranges_each_repeat_identity_check_and_localapi_dial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = bytes(range(256)) * 16
    chunk_size = 512
    plan = _plan(data, chunk_size=chunk_size, strategy="single_provider_range")
    fake = FakeUpgradedLocalAPI(data)
    monkeypatch.setattr(consumer, "TailscaleLocalAPI", fake)
    monkeypatch.setattr(consumer, "_open_provider_request", _forbid_urllib_overlay)

    result = consumer.download_from_plan(plan, tmp_path, timeout=2)
    fake.finish()

    chunk_count = len(json.loads(plan["chunks_json"]))
    assert len(fake.dial_calls) == chunk_count + 1  # one HEAD proof + one per GET
    assert len(fake.records) == chunk_count + 1
    assert fake.records[0]["method"] == "HEAD"
    get_records = [record for record in fake.records if record["method"] == "GET"]
    assert len(get_records) == chunk_count
    assert all(record["range"] for record in get_records)
    assert Path(result["output_path"]).read_bytes() == data
    assert len(result["endpoints_used"]) == chunk_count
    assert all(
        item["observed_provider_peer_id"] == "2"
        and item["observed_consumer_peer_id"] == "4"
        for item in result["endpoints_used"].values()
    )


@pytest.mark.parametrize(
    ("header_kind", "strategy"),
    [
        ("content_length", "single_provider"),
        ("content_encoding", "single_provider"),
        ("transfer_encoding", "single_provider"),
        ("content_range", "single_provider_range"),
    ],
)
def test_localapi_provider_ambiguous_framing_is_rejected_on_head_before_get(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    header_kind: str,
    strategy: str,
) -> None:
    data = b"ambiguous-framing-must-not-reach-body" * 8
    headers = {
        "content_length": (f"Content-Length: {len(data)}",),
        "content_encoding": ("Content-Encoding: identity",),
        "transfer_encoding": ("Transfer-Encoding: chunked",),
        "content_range": (f"Content-Range: bytes 0-{len(data) - 1}/{len(data)}",),
    }[header_kind]
    plan = _plan(data, chunk_size=len(data), strategy=strategy)
    fake = FakeUpgradedLocalAPI(data, extra_response_headers=headers)
    monkeypatch.setattr(consumer, "TailscaleLocalAPI", fake)
    monkeypatch.setattr(consumer, "_open_provider_request", _forbid_urllib_overlay)

    with pytest.raises(consumer.DownloadError):
        consumer.download_from_plan(plan, tmp_path, timeout=2)
    fake.finish()

    assert [record["method"] for record in fake.records] == ["HEAD"]
    assert not (tmp_path / plan["content_hash"].replace(":", "_")).exists()


@pytest.mark.parametrize(
    ("values", "range_required"),
    [
        (
            [("Content-Length", "5, 5")],
            False,
        ),
        (
            [
                ("Content-Length", "5"),
                ("Content-Range", "bytes 0-4/10, bytes 0-4/10"),
            ],
            True,
        ),
        (
            [
                ("Content-Length", "5"),
                ("Content-Encoding", "identity, identity"),
            ],
            False,
        ),
        (
            [
                ("Content-Length", "5"),
                ("Transfer-Encoding", "chunked"),
            ],
            False,
        ),
    ],
)
def test_shared_framing_validator_rejects_comma_merged_or_te_cl_headers(
    values: list[tuple[str, str]],
    range_required: bool,
) -> None:
    headers = Message()
    for name, value in values:
        headers[name] = value
    response = consumer._OpenedProviderResponse(
        SimpleNamespace(headers=headers, close=lambda: None),
        transport_evidence={},
    )
    with pytest.raises(consumer.RangeResponseError):
        consumer._validate_provider_response_framing(
            response,
            range_required=range_required,
        )


@pytest.mark.parametrize(
    "failure_code",
    [
        "peer_identity_mismatch",
        "post_dial_peer_identity_changed",
        "dial_self_rejected",
        "dial_rejected",
    ],
)
def test_localapi_identity_or_upgrade_failure_never_sends_provider_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_code: str,
) -> None:
    data = b"must-never-leave-after-failed-proof"
    plan = _plan(data, chunk_size=len(data), strategy="single_provider")
    fake = FakeUpgradedLocalAPI(data, fail_code=failure_code)
    monkeypatch.setattr(consumer, "TailscaleLocalAPI", fake)
    monkeypatch.setattr(consumer, "_open_provider_request", _forbid_urllib_overlay)

    with pytest.raises(consumer.DownloadError):
        consumer.download_from_plan(plan, tmp_path, timeout=2)
    fake.finish()

    assert len(fake.dial_calls) == 1
    assert fake.records == []
    final_name = plan["content_hash"].replace(":", "_")
    assert not (tmp_path / final_name).exists()


def _candidate(index: int, address: str) -> consumer.EndpointCandidate:
    return consumer.EndpointCandidate(
        url=f"http://[{address}]:18080" if ":" in address else f"http://{address}:18080",
        path_type="overlay",
        transport_security="wireguard",
        candidate_index=index,
        transport_mode="tailscale_localapi",
        overlay_provider="headscale",
        expected_provider_peer_id="7",
        expected_consumer_peer_id="8",
        expected_address=address,
    )


def _validate(probe_calls: list[str], failing: set[str]):
    provider = consumer.Provider(
        provider_id="provider-a",
        endpoint_candidates=(
            _candidate(0, "100.96.0.6"),
            _candidate(1, "fd7a:115c:a1e0::6"),
        ),
    )

    def fake_probe(_provider_id, candidate, **_kwargs):
        probe_calls.append(candidate.expected_address)
        if candidate.expected_address in failing:
            raise TailscaleLocalAPIError(
                "localapi_timeout",
                "simulated transient endpoint timeout",
            )
        return 12, {"observed_address": candidate.expected_address}

    return provider, fake_probe


def test_repeatedly_dead_endpoint_candidate_is_not_reprobed_every_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consumer.reset_endpoint_failure_cache()
    probe_calls: list[str] = []
    provider, fake_probe = _validate(probe_calls, {"fd7a:115c:a1e0::6"})
    monkeypatch.setattr(consumer, "_probe_endpoint_candidate", fake_probe)

    def run():
        return consumer._validated_endpoint_candidates(
            {"plan_id": "plan_x", "consumer_id": "consumer-a"},
            {"provider-a": provider},
            probe_chunk=None,
            total_bytes=None,
            expected_length=None,
            range_required=False,
            token_resolver=lambda _pid: "token",
            continue_callback=None,
            timeout=2,
        )

    validated, evidence = run()
    # First plan still pays for the full candidate sweep and records why the
    # Overlay IPv6 address was rejected.
    assert probe_calls == ["100.96.0.6", "fd7a:115c:a1e0::6"]
    assert [item["result"] for item in evidence] == ["validated", "rejected"]
    assert validated["provider-a"].endpoint_candidates[0].expected_address == "100.96.0.6"

    probe_calls.clear()
    validated, evidence = run()
    # The second plan skips the address that just failed.
    assert probe_calls == ["100.96.0.6"]
    assert [item["result"] for item in evidence] == ["validated"]
    assert validated["provider-a"].endpoint_candidates[0].expected_address == "100.96.0.6"


def test_suppressed_candidate_is_retried_when_nothing_else_validates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consumer.reset_endpoint_failure_cache()
    probe_calls: list[str] = []
    provider, fake_probe = _validate(probe_calls, {"fd7a:115c:a1e0::6"})
    monkeypatch.setattr(consumer, "_probe_endpoint_candidate", fake_probe)

    def run():
        return consumer._validated_endpoint_candidates(
            {"plan_id": "plan_x", "consumer_id": "consumer-a"},
            {"provider-a": provider},
            probe_chunk=None,
            total_bytes=None,
            expected_length=None,
            range_required=False,
            token_resolver=lambda _pid: "token",
            continue_callback=None,
            timeout=2,
        )

    run()

    # Now the previously good address starts failing too. The suppressed IPv6
    # candidate must be reconsidered rather than leaving the provider with no
    # endpoint at all.
    probe_calls.clear()
    _, fake_probe_both = _validate(probe_calls, {"100.96.0.6"})
    monkeypatch.setattr(consumer, "_probe_endpoint_candidate", fake_probe_both)
    validated, evidence = run()

    assert probe_calls == ["100.96.0.6", "fd7a:115c:a1e0::6"]
    assert validated["provider-a"].endpoint_candidates[0].expected_address == (
        "fd7a:115c:a1e0::6"
    )
    assert [item["error_code"] for item in evidence if item["result"] == "rejected"] == [
        "localapi_timeout"
    ]


def test_endpoint_validation_token_failure_propagates_without_opening_circuit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consumer.reset_endpoint_failure_cache()
    provider, _fake_probe = _validate([], set())
    probe = lambda *_args, **_kwargs: pytest.fail("probe must not run without a token")
    monkeypatch.setattr(consumer, "_probe_endpoint_candidate", probe)

    def token_failure(_provider_id: str) -> str:
        raise RuntimeError("control plane token refresh failed")

    with pytest.raises(RuntimeError, match="token refresh"):
        consumer._validated_endpoint_candidates(
            {"plan_id": "plan-token-failure", "consumer_id": "consumer-a"},
            {provider.provider_id: provider},
            probe_chunk=None,
            total_bytes=None,
            expected_length=None,
            range_required=False,
            token_resolver=token_failure,
            continue_callback=None,
            timeout=2,
        )

    assert not consumer._endpoint_recently_failed(
        provider.provider_id,
        provider.endpoint_candidates[0],
        now=consumer.time.monotonic(),
    )
    consumer.reset_endpoint_failure_cache()


def test_runtime_endpoint_circuit_breaker_is_thread_safe_and_half_open() -> None:
    consumer.reset_endpoint_failure_cache()
    provider = consumer.Provider(
        provider_id="provider-circuit",
        endpoint_candidates=(
            _candidate(0, "100.96.0.6"),
            _candidate(1, "fd7a:115c:a1e0::6"),
        ),
    )
    first, second = provider.endpoint_candidates

    def mutate(index: int) -> None:
        candidate = first if index % 2 == 0 else second
        consumer._record_endpoint_failure(
            provider.provider_id,
            candidate,
            now=100.0 + index / 1000.0,
        )
        consumer._endpoint_recently_failed(
            provider.provider_id,
            candidate,
            now=101.0,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
        list(executor.map(mutate, range(128)))

    consumer.reset_endpoint_failure_cache()
    consumer._record_endpoint_failure(provider.provider_id, first, now=10.0)
    assert consumer._runtime_endpoint_candidates(provider, now=20.0) == (second,)

    consumer._record_endpoint_failure(provider.provider_id, second, now=11.0)
    barrier = threading.Barrier(16)

    def half_open(_index: int):
        barrier.wait(timeout=2)
        return consumer._runtime_endpoint_candidates(provider, now=20.0)

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
        selections = list(executor.map(half_open, range(16)))

    winners = [selection[0] for selection in selections if selection]
    assert winners == [first]
    consumer._clear_endpoint_failure(provider.provider_id, winners[0])
    assert consumer._runtime_endpoint_candidates(provider, now=20.0) == (first,)
    consumer.reset_endpoint_failure_cache()
