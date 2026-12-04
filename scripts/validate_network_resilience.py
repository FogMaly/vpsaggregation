#!/usr/bin/env python3
"""Bounded, loopback-only capacity and fault validation harness.

The default mode prints a plan and opens no sockets. Execution always starts
ephemeral HTTP fixtures on 127.0.0.1; this program has no external target or
mutation option and therefore cannot stop or reconfigure deployed services.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import functools
import http.client
import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterable, List, Optional, Sequence


PROFILES: Dict[str, Dict[str, int]] = {
    "S": {
        "registered_devices": 100,
        "simultaneously_online": 80,
        "sites": 5,
        "regions": 1,
        "sample_requests": 1_000,
        "sample_concurrency": 20,
    },
    "M": {
        "registered_devices": 1_000,
        "simultaneously_online": 700,
        "sites": 30,
        "regions": 3,
        "sample_requests": 5_000,
        "sample_concurrency": 64,
    },
    "L": {
        "registered_devices": 10_000,
        "simultaneously_online": 3_000,
        "sites": 100,
        "regions": 5,
        "sample_requests": 20_000,
        "sample_concurrency": 128,
    },
}

SCENARIOS = ("healthy", "node-loss", "region-loss", "overload")
MAX_REQUESTS = 100_000
MAX_CONCURRENCY = 256
MAX_PAYLOAD_BYTES = 1_048_576
MAX_TOTAL_PAYLOAD_BYTES = 1_073_741_824


@dataclasses.dataclass
class EndpointState:
    name: str
    region: str
    scenario: str
    payload_bytes: int
    total_requests: int = 0
    successful_requests: int = 0
    injected_failures: int = 0
    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)

    def response_status(self) -> int:
        with self.lock:
            self.total_requests += 1
            ordinal = self.total_requests
            status = 200
            if self.scenario == "node-loss" and self.name == "tokyo-a":
                status = 503
            elif self.scenario == "region-loss" and self.region == "tokyo":
                status = 503
            elif (
                self.scenario == "overload"
                and self.name.endswith("-a")
                and ordinal % 3 == 0
            ):
                status = 429

            if status == 200:
                self.successful_requests += 1
            else:
                self.injected_failures += 1
            return status

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "name": self.name,
                "region": self.region,
                "total_requests": self.total_requests,
                "successful_requests": self.successful_requests,
                "injected_failures": self.injected_failures,
            }


class LoopbackHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, state: EndpointState) -> None:
        super().__init__(("127.0.0.1", 0), LoopbackHandler)
        self.endpoint_state = state


class LoopbackHandler(BaseHTTPRequestHandler):
    server: LoopbackHTTPServer

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.path not in ("/healthz", "/payload"):
            self.send_error(404)
            return

        status = self.server.endpoint_state.response_status()
        if status != 200:
            body = b"injected fault\n"
        elif self.path == "/healthz":
            body = b"ok\n"
        else:
            body = b"x" * self.server.endpoint_state.payload_bytes

        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *args: object) -> None:
        return


@dataclasses.dataclass(frozen=True)
class RunningEndpoint:
    state: EndpointState
    server: LoopbackHTTPServer
    thread: threading.Thread

    @property
    def port(self) -> int:
        host, port = self.server.server_address
        if host != "127.0.0.1":
            raise RuntimeError("validation endpoint escaped loopback")
        return int(port)


class LoopbackCluster:
    def __init__(self, scenario: str, payload_bytes: int) -> None:
        self.scenario = scenario
        self.payload_bytes = payload_bytes
        self.endpoints: List[RunningEndpoint] = []

    def __enter__(self) -> "LoopbackCluster":
        definitions = (
            ("tokyo-a", "tokyo"),
            ("tokyo-b", "tokyo"),
            ("frankfurt-a", "frankfurt"),
            ("frankfurt-b", "frankfurt"),
        )
        try:
            for name, region in definitions:
                state = EndpointState(name, region, self.scenario, self.payload_bytes)
                server = LoopbackHTTPServer(state)
                thread = threading.Thread(
                    target=server.serve_forever,
                    name=f"loopback-{name}",
                    daemon=True,
                )
                thread.start()
                self.endpoints.append(RunningEndpoint(state, server, thread))
        except Exception:
            self.close()
            raise
        return self

    def close(self) -> None:
        for endpoint in self.endpoints:
            endpoint.server.shutdown()
        for endpoint in self.endpoints:
            endpoint.server.server_close()
            endpoint.thread.join(timeout=5)
        self.endpoints.clear()

    def __exit__(self, *exc_info: object) -> None:
        self.close()


@dataclasses.dataclass(frozen=True)
class OperationResult:
    success: bool
    attempts: int
    latency_ms: float
    endpoint: Optional[str]
    bytes_received: int


def execute_operation(
    operation_index: int,
    endpoints: Sequence[RunningEndpoint],
    payload_bytes: int,
    timeout_seconds: float,
) -> OperationResult:
    started = time.perf_counter()
    attempts = 0
    endpoint_count = len(endpoints)

    for offset in range(endpoint_count):
        endpoint = endpoints[(operation_index + offset) % endpoint_count]
        attempts += 1
        connection = http.client.HTTPConnection(
            "127.0.0.1", endpoint.port, timeout=timeout_seconds
        )
        try:
            connection.request("GET", "/payload")
            response = connection.getresponse()
            body = response.read(MAX_PAYLOAD_BYTES + 1)
            if response.status == 200 and len(body) == payload_bytes:
                return OperationResult(
                    success=True,
                    attempts=attempts,
                    latency_ms=(time.perf_counter() - started) * 1000,
                    endpoint=endpoint.state.name,
                    bytes_received=len(body),
                )
        except (OSError, http.client.HTTPException):
            pass
        finally:
            connection.close()

    return OperationResult(
        success=False,
        attempts=attempts,
        latency_ms=(time.perf_counter() - started) * 1000,
        endpoint=None,
        bytes_received=0,
    )


def bounded_results(
    executor: concurrent.futures.ThreadPoolExecutor,
    worker: Any,
    total: int,
    concurrency: int,
) -> Iterable[OperationResult]:
    """Keep at most ``concurrency`` futures live for bounded memory use."""
    indices = iter(range(total))
    pending = {
        executor.submit(worker, next(indices))
        for _ in range(min(total, concurrency))
    }
    while pending:
        done, pending = concurrent.futures.wait(
            pending, return_when=concurrent.futures.FIRST_COMPLETED
        )
        for future in done:
            yield future.result()
            try:
                pending.add(executor.submit(worker, next(indices)))
            except StopIteration:
                pass


def percentile(sorted_values: Sequence[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = max(0, math.ceil(len(sorted_values) * fraction) - 1)
    return round(sorted_values[index], 3)


def validate_limits(
    requests: int, concurrency: int, payload_bytes: int, timeout_seconds: float
) -> None:
    if not 1 <= requests <= MAX_REQUESTS:
        raise ValueError(f"requests must be between 1 and {MAX_REQUESTS}")
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
    if not 0 <= payload_bytes <= MAX_PAYLOAD_BYTES:
        raise ValueError(f"payload bytes must be between 0 and {MAX_PAYLOAD_BYTES}")
    if requests * payload_bytes > MAX_TOTAL_PAYLOAD_BYTES:
        raise ValueError(
            "requested loopback payload exceeds the 1 GiB safety limit; "
            "reduce requests or payload bytes"
        )
    if not 0.1 <= timeout_seconds <= 10.0:
        raise ValueError("timeout must be between 0.1 and 10 seconds")


def validate_profile_scenario(profile: str, scenario: str) -> None:
    if profile not in PROFILES:
        raise ValueError(f"unknown profile: {profile}")
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario: {scenario}")


def run_loopback_validation(
    *,
    profile: str,
    scenario: str,
    requests: int,
    concurrency: int,
    payload_bytes: int,
    timeout_seconds: float,
) -> Dict[str, Any]:
    validate_limits(requests, concurrency, payload_bytes, timeout_seconds)
    validate_profile_scenario(profile, scenario)

    latencies: List[float] = []
    successes = 0
    received_bytes = 0
    total_attempts = 0
    fallback_operations = 0

    with LoopbackCluster(scenario, payload_bytes) as cluster:
        worker = functools.partial(
            execute_operation,
            endpoints=tuple(cluster.endpoints),
            payload_bytes=payload_bytes,
            timeout_seconds=timeout_seconds,
        )
        started = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=concurrency, thread_name_prefix="validation-client"
        ) as executor:
            results = bounded_results(executor, worker, requests, concurrency)
            for result in results:
                latencies.append(result.latency_ms)
                total_attempts += result.attempts
                fallback_operations += int(result.attempts > 1)
                if result.success:
                    successes += 1
                    received_bytes += result.bytes_received
        elapsed = max(time.perf_counter() - started, 0.000001)
        endpoint_metrics = [endpoint.state.snapshot() for endpoint in cluster.endpoints]
        loopback_addresses = [f"127.0.0.1:{endpoint.port}" for endpoint in cluster.endpoints]

    latencies.sort()
    injected_failures = sum(item["injected_failures"] for item in endpoint_metrics)
    failures = requests - successes
    accepted = failures == 0
    if scenario != "healthy":
        accepted = accepted and fallback_operations > 0 and injected_failures > 0

    return {
        "mode": "loopback",
        "network_opened": True,
        "external_network_access": False,
        "accepted": accepted,
        "profile": profile,
        "scenario": scenario,
        "requests": requests,
        "concurrency": concurrency,
        "payload_bytes": payload_bytes,
        "successful_operations": successes,
        "failed_operations": failures,
        "success_rate": round(successes / requests, 6),
        "total_attempts": total_attempts,
        "fallback_operations": fallback_operations,
        "injected_failures": injected_failures,
        "elapsed_seconds": round(elapsed, 3),
        "operations_per_second": round(requests / elapsed, 2),
        "payload_mib_per_second": round(received_bytes / elapsed / 1_048_576, 3),
        "latency_ms": {
            "p50": percentile(latencies, 0.50),
            "p95": percentile(latencies, 0.95),
            "p99": percentile(latencies, 0.99),
        },
        "endpoint_metrics": endpoint_metrics,
        "bound_addresses": loopback_addresses,
        "production_mutations": 0,
        "notice": (
            "Synthetic HTTP fallback evidence only; it does not exercise DERP, "
            "Headscale, WireGuard, DNS, STUN, or certify a production SLA."
        ),
    }


def build_plan(
    *,
    profile: str,
    scenario: str,
    requests: int,
    concurrency: int,
    payload_bytes: int,
    timeout_seconds: float,
) -> Dict[str, Any]:
    validate_limits(requests, concurrency, payload_bytes, timeout_seconds)
    validate_profile_scenario(profile, scenario)
    return {
        "mode": "dry-run",
        "network_opened": False,
        "production_mutations": 0,
        "profile": profile,
        "profile_targets": {
            key: value
            for key, value in PROFILES[profile].items()
            if not key.startswith("sample_")
        },
        "synthetic_sample": {
            "scenario": scenario,
            "requests": requests,
            "concurrency": concurrency,
            "payload_bytes": payload_bytes,
            "timeout_seconds": timeout_seconds,
            "bind": "127.0.0.1 with ephemeral ports",
        },
        "execute": "add --run-loopback to start only local synthetic fixtures",
        "notice": (
            "S/M/L values are validation targets from the architecture plan, not "
            "capacity claims. Real acceptance requires controlled infrastructure tests."
        ),
    }


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dry-run by default; explicit execution is loopback-only."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run-loopback", action="store_true")
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan without opening sockets (the default)",
    )
    parser.add_argument("--profile", choices=sorted(PROFILES), default="S")
    parser.add_argument("--scenario", choices=SCENARIOS, default="node-loss")
    parser.add_argument("--requests", type=int)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--payload-bytes", type=int, default=1024)
    parser.add_argument("--timeout-seconds", type=float, default=2.0)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    profile = PROFILES[args.profile]
    requests = (
        profile["sample_requests"] if args.requests is None else args.requests
    )
    concurrency = (
        profile["sample_concurrency"]
        if args.concurrency is None
        else args.concurrency
    )

    try:
        if args.run_loopback:
            report = run_loopback_validation(
                profile=args.profile,
                scenario=args.scenario,
                requests=requests,
                concurrency=concurrency,
                payload_bytes=args.payload_bytes,
                timeout_seconds=args.timeout_seconds,
            )
        else:
            report = build_plan(
                profile=args.profile,
                scenario=args.scenario,
                requests=requests,
                concurrency=concurrency,
                payload_bytes=args.payload_bytes,
                timeout_seconds=args.timeout_seconds,
            )
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True))
        return 2

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("accepted", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
