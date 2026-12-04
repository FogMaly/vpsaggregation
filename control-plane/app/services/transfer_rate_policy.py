"""Evidence-based concurrency and bandwidth budgets for transfer links."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable


MIB = 1024 * 1024
_FAST_RATE_SAMPLE_MIN_BYTES = 32 * MIB

_COLD_START_CAPS = {
    "https": 1,
    "relay": 1,
    "unknown": 1,
    "subnet": 1,
    "direct": 2,
    "lan": 4,
}
_PROVEN_CAPS = {
    "https": 4,
    "relay": 1,
    "unknown": 1,
    "subnet": 2,
    "direct": 4,
    "lan": 8,
}


@dataclass(frozen=True)
class TransferLinkObservation:
    """One terminal plan result attributable to a single Provider link."""

    success: bool
    parallelism: int
    avg_mbps: float | None = None
    bytes_transferred: int = 0
    duration_ms: int | None = None
    observed_at: datetime | None = None


@dataclass(frozen=True)
class TransferLinkSnapshot:
    """Recent point-in-time network evidence for a Consumer-to-Provider link."""

    path_type: str = "unknown"
    rtt_ms: float | None = None
    jitter_ms: float | None = None
    packet_loss_pct: float | None = None
    throughput_mbps: float | None = None
    successful: bool = True
    direction: str = "unobserved"


@dataclass(frozen=True)
class TransferRateAllocation:
    provider_id: str
    path_type: str
    network_path_type: str
    preferred_transport: str
    parallelism_cap: int
    bandwidth_budget_mbps: float | None
    effective_throughput_mbps: float | None
    sample_count: int
    success_count: int
    failure_rate: float | None
    confidence: str
    reasons: tuple[str, ...]
    telemetry_direction: str = "unobserved"

    def as_dict(self) -> dict[str, object]:
        return {
            "path_type": self.path_type,
            "preferred_path": self.path_type,
            "network_path_type": self.network_path_type,
            "preferred_transport": self.preferred_transport,
            "parallelism_cap": self.parallelism_cap,
            "bandwidth_budget_mbps": self.bandwidth_budget_mbps,
            "effective_throughput_mbps": self.effective_throughput_mbps,
            "sample_count": self.sample_count,
            "success_count": self.success_count,
            "failure_rate": self.failure_rate,
            "confidence": self.confidence,
            "telemetry_direction": self.telemetry_direction,
            "reasons": list(self.reasons),
            # This is a scheduling envelope, not an underlay reservation.
            "qos_guarantee": False,
        }


class TransferRatePolicy:
    """Allocate link concurrency conservatively and promote it with evidence."""

    def __init__(
        self,
        *,
        max_parallelism: int | None = None,
        bandwidth_headroom_ratio: float = 0.85,
        failure_rate_threshold: float = 0.25,
        min_parallel_samples: int = 2,
        min_rate_sample_bytes: int = MIB,
        https_cold_start_parallelism: int = 1,
        max_aggregate_https_streams: int | None = None,
    ) -> None:
        if max_parallelism is not None and max_parallelism <= 0:
            raise ValueError("max_parallelism must be positive")
        if max_aggregate_https_streams is not None and max_aggregate_https_streams <= 0:
            raise ValueError("max_aggregate_https_streams must be positive")
        if not 0 < bandwidth_headroom_ratio <= 1:
            raise ValueError("bandwidth_headroom_ratio must be between zero and one")
        if not 0 <= failure_rate_threshold < 1:
            raise ValueError("failure_rate_threshold must be between zero and one")
        if min_parallel_samples <= 0 or min_rate_sample_bytes < 0:
            raise ValueError("history sample limits are invalid")
        if not 1 <= https_cold_start_parallelism <= _PROVEN_CAPS["https"]:
            raise ValueError("HTTPS cold-start parallelism must be between 1 and 4")
        self.max_parallelism = max_parallelism
        self.max_aggregate_https_streams = max_aggregate_https_streams
        self.bandwidth_headroom_ratio = bandwidth_headroom_ratio
        self.failure_rate_threshold = failure_rate_threshold
        self.min_parallel_samples = min_parallel_samples
        self.min_rate_sample_bytes = min_rate_sample_bytes
        self.https_cold_start_parallelism = https_cold_start_parallelism

    def allocate(
        self,
        provider_id: str,
        *,
        snapshot: TransferLinkSnapshot | None = None,
        observations: Iterable[TransferLinkObservation] = (),
        declared_bandwidth_mbps: float | None = None,
        transport_mode: str = "tailscale_localapi",
    ) -> TransferRateAllocation:
        snapshot = snapshot or TransferLinkSnapshot()
        network_path_type = self._path_type(snapshot.path_type)
        preferred_transport = (
            "https" if transport_mode == "https" else "tailscale_localapi"
        )
        path_type = "https" if preferred_transport == "https" else network_path_type
        history = tuple(
            item for item in observations if isinstance(item.parallelism, int) and item.parallelism > 0
        )
        success_count = sum(1 for item in history if item.success)
        failure_rate = (
            (len(history) - success_count) / len(history)
            if history
            else None
        )
        effective_throughput = self._effective_throughput(history)
        reasons = [f"path_{path_type}"]

        cold_cap = self.https_cold_start_parallelism if path_type == "https" else _COLD_START_CAPS[path_type]
        proven_cap = _PROVEN_CAPS[path_type]
        cap = cold_cap if self.max_parallelism is None else min(cold_cap, self.max_parallelism)

        # Promotion is deliberately incremental. A level is unlocked only by
        # repeated successful observations at the previous concurrency level.
        if proven_cap > cap:
            level = max(cap, 1)
            while level < proven_cap:
                level_observations = [item for item in history if item.parallelism == level]
                if len(level_observations) < self.min_parallel_samples:
                    break
                level_success_rate = sum(item.success for item in level_observations) / len(level_observations)
                if level_success_rate < 1 - self.failure_rate_threshold:
                    break
                next_level = min(level * 2, proven_cap)
                cap = next_level
                reasons.append(f"history_promoted_to_{next_level}")
                level = next_level

        parallel_history = [item for item in history if item.parallelism > 1]
        if len(history) >= self.min_parallel_samples and all(
            not item.success for item in history[: self.min_parallel_samples]
        ):
            cap = 1
            reasons.append("consecutive_failures")
        if len(parallel_history) >= self.min_parallel_samples:
            parallel_failure_rate = (
                sum(not item.success for item in parallel_history) / len(parallel_history)
            )
            if parallel_failure_rate >= self.failure_rate_threshold:
                cap = 1
                reasons.append("parallel_failure_rate_high")
        if len(history) >= self.min_parallel_samples and failure_rate is not None:
            if failure_rate >= self.failure_rate_threshold:
                cap = 1
                reasons.append("overall_failure_rate_high")

        if effective_throughput is not None and path_type != "https":
            throughput_cap = self._throughput_cap(effective_throughput)
            if throughput_cap < cap:
                cap = throughput_cap
                reasons.append("effective_throughput_cap")

        if preferred_transport == "tailscale_localapi":
            if not snapshot.successful:
                cap = 1
                reasons.append("latest_link_probe_failed")
            if snapshot.packet_loss_pct is not None and snapshot.packet_loss_pct >= 2:
                cap = 1
                reasons.append("packet_loss_high")
            if snapshot.jitter_ms is not None and snapshot.jitter_ms >= 100:
                cap = 1
                reasons.append("jitter_high")
            if snapshot.rtt_ms is not None:
                if snapshot.rtt_ms >= 250:
                    cap = 1
                    reasons.append("rtt_very_high")
                elif snapshot.rtt_ms >= 120 and cap > 2:
                    cap = 2
                    reasons.append("rtt_high")

        budget_candidates = [
            value
            for value in (
                effective_throughput,
                (
                    self._positive(snapshot.throughput_mbps)
                    if snapshot.successful
                    and preferred_transport == "tailscale_localapi"
                    else None
                ),
                self._positive(declared_bandwidth_mbps),
            )
            if value is not None
        ]
        bandwidth_budget = (
            round(min(budget_candidates) * self.bandwidth_headroom_ratio, 4)
            if budget_candidates
            else None
        )
        if effective_throughput is not None:
            reasons.append("budget_from_effective_throughput")
        elif (
            snapshot.throughput_mbps is not None
            and snapshot.successful
            and preferred_transport == "tailscale_localapi"
        ):
            reasons.append("budget_from_link_probe")
        elif declared_bandwidth_mbps is not None:
            reasons.append("budget_from_declared_capacity")
        else:
            reasons.append("bandwidth_unobserved")

        confidence = (
            "measured"
            if len(history) >= self.min_parallel_samples and effective_throughput is not None
            else "observed"
            if history
            or (
                preferred_transport == "tailscale_localapi"
                and snapshot.direction != "unobserved"
            )
            else "cold_start"
        )
        return TransferRateAllocation(
            provider_id=provider_id,
            path_type=path_type,
            network_path_type=network_path_type,
            preferred_transport=preferred_transport,
            parallelism_cap=max(
                1,
                cap if self.max_parallelism is None else min(cap, self.max_parallelism),
            ),
            bandwidth_budget_mbps=bandwidth_budget,
            effective_throughput_mbps=(
                round(effective_throughput, 4) if effective_throughput is not None else None
            ),
            sample_count=len(history),
            success_count=success_count,
            failure_rate=round(failure_rate, 4) if failure_rate is not None else None,
            confidence=confidence,
            reasons=tuple(dict.fromkeys(reasons)),
            telemetry_direction=snapshot.direction,
        )

    def combine(
        self,
        allocations: Iterable[TransferRateAllocation],
    ) -> TransferRateAllocation:
        items = tuple(allocations)
        if not items:
            return self.allocate("aggregate")
        # Consumer workers enforce per-Provider BoundedSemaphore(parallelism_cap)
        # limiters, so multi-Provider transfers can safely run up to the bounded
        # sum of each Provider's allocated concurrency.
        total_cap = sum(item.parallelism_cap for item in items)
        cap = total_cap if self.max_parallelism is None else min(total_cap, self.max_parallelism)
        if (
            self.max_aggregate_https_streams is not None
            and any(item.path_type == "https" for item in items)
        ):
            cap = min(cap, self.max_aggregate_https_streams)
        budgets = [item.bandwidth_budget_mbps for item in items]
        budget = (
            round(sum(value for value in budgets if value is not None), 4)
            if all(value is not None for value in budgets)
            else None
        )
        throughputs = [item.effective_throughput_mbps for item in items]
        effective = (
            round(sum(value for value in throughputs if value is not None), 4)
            if all(value is not None for value in throughputs)
            else None
        )
        sample_count = sum(item.sample_count for item in items)
        success_count = sum(item.success_count for item in items)
        failure_rate = (
            (sample_count - success_count) / sample_count
            if sample_count
            else None
        )
        path_types = {item.path_type for item in items}
        return TransferRateAllocation(
            provider_id="aggregate",
            path_type=next(iter(path_types)) if len(path_types) == 1 else "mixed",
            network_path_type=(
                next(iter({item.network_path_type for item in items}))
                if len({item.network_path_type for item in items}) == 1
                else "mixed"
            ),
            preferred_transport=(
                next(iter({item.preferred_transport for item in items}))
                if len({item.preferred_transport for item in items}) == 1
                else "mixed"
            ),
            parallelism_cap=max(cap, 1),
            bandwidth_budget_mbps=budget,
            effective_throughput_mbps=effective,
            sample_count=sample_count,
            success_count=success_count,
            failure_rate=round(failure_rate, 4) if failure_rate is not None else None,
            confidence=(
                "measured"
                if all(item.confidence == "measured" for item in items)
                else "observed"
                if any(item.confidence != "cold_start" for item in items)
                else "cold_start"
            ),
            reasons=("aggregate_provider_link_budgets",),
        )

    def _effective_throughput(
        self,
        observations: tuple[TransferLinkObservation, ...],
    ) -> float | None:
        samples = [
            (float(item.avg_mbps), item.bytes_transferred)
            for item in observations
            if (
                item.success
                and self._positive(item.avg_mbps) is not None
                and item.bytes_transferred >= self.min_rate_sample_bytes
                and (
                    item.duration_ms is None
                    or item.duration_ms >= 1000
                    or item.bytes_transferred >= _FAST_RATE_SAMPLE_MIN_BYTES
                )
            )
        ]
        if not samples:
            return None
        # Tiny canaries are dominated by fixed dial/token/checkpoint costs and
        # must not outweigh a verified large-object baseline. Weighting by
        # delivered bytes estimates the goodput seen by the actual workload.
        midpoint = sum(weight for _rate, weight in samples) / 2
        cumulative = 0
        for rate, weight in sorted(samples):
            cumulative += weight
            if cumulative >= midpoint:
                return rate
        return samples[-1][0]

    @staticmethod
    def _throughput_cap(effective_throughput_mbps: float) -> int:
        if effective_throughput_mbps < 5:
            return 1
        if effective_throughput_mbps < 25:
            return 2
        if effective_throughput_mbps < 100:
            return 4
        return 8

    @staticmethod
    def _path_type(value: str) -> str:
        normalized = str(value or "unknown").strip().lower()
        return normalized if normalized in _COLD_START_CAPS else "unknown"

    @staticmethod
    def _positive(value: float | None) -> float | None:
        if value is None:
            return None
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
