"""Process-local, fail-closed snapshots for Overlay control readiness.

The authenticated Headscale preflight is intentionally a deep probe: it reads
multiple inventories, policy state, and the public login endpoint.  Running it
inside every ``/ready`` request both amplifies upstream DNS failures and lets a
readiness poll create load on the dependency it is measuring.  A background
worker publishes completed probes here; request handlers only consume a
bounded-age snapshot.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class OverlayControlHealthSnapshot:
    """Last completed Overlay control probe in this API process."""

    healthy: bool
    checked_at: float
    consecutive_failures: int
    error_code: str | None = None


class OverlayControlHealthCache:
    """Keep readiness stable across isolated transient provider failures.

    There is no grace period before the first successful probe: startup stays
    fail closed.  Once a complete authenticated preflight succeeds, a bounded
    number of consecutive failures may be tolerated to avoid readiness
    flapping on a single DNS packet loss.  A stale snapshot always fails
    closed regardless of the failure threshold.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(failure_threshold, bool) or not 1 <= failure_threshold <= 10:
            raise ValueError("overlay failure threshold must be between 1 and 10")
        self.failure_threshold = failure_threshold
        self._clock = clock
        self._snapshot: OverlayControlHealthSnapshot | None = None
        self._has_success = False

    def publish_success(self) -> OverlayControlHealthSnapshot:
        self._has_success = True
        snapshot = OverlayControlHealthSnapshot(
            healthy=True,
            checked_at=self._clock(),
            consecutive_failures=0,
            error_code=None,
        )
        self._snapshot = snapshot
        return snapshot

    def publish_failure(self, error_code: str) -> OverlayControlHealthSnapshot:
        previous_failures = (
            self._snapshot.consecutive_failures if self._snapshot is not None else 0
        )
        consecutive_failures = min(previous_failures + 1, self.failure_threshold)
        healthy = bool(
            self._has_success and consecutive_failures < self.failure_threshold
        )
        snapshot = OverlayControlHealthSnapshot(
            healthy=healthy,
            checked_at=self._clock(),
            consecutive_failures=consecutive_failures,
            error_code=(error_code or "overlay_control_check_failed")[:64],
        )
        self._snapshot = snapshot
        return snapshot

    def get(self, *, max_age_seconds: float) -> OverlayControlHealthSnapshot | None:
        if max_age_seconds <= 0:
            raise ValueError("overlay control snapshot max age must be positive")
        snapshot = self._snapshot
        if snapshot is None:
            return None
        age = self._clock() - snapshot.checked_at
        if age < 0 or age > max_age_seconds:
            return None
        return snapshot

    def clear(self) -> None:
        self._snapshot = None
        self._has_success = False


overlay_control_health_cache = OverlayControlHealthCache()
