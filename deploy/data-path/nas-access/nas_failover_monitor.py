#!/usr/bin/env python3
"""Zero-cost Cloudflare Tunnel CNAME failover monitor for nas.fogidc.com.

Probes independent per-tunnel health endpoints (each restricted to /_access/healthz
and returning HTTP 200 with exact body 'fognas-nas-ready' only when that relay's
SafeLine + local SSH tunnel to Synology DSM are healthy). On consecutive primary
failures, switches the proxied Cloudflare CNAME record for nas.fogidc.com to the
healthy secondary tunnel target (<UUID>.cfargotunnel.com) using a zone-scoped
Zone:DNS:Edit API token.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import signal
import ssl
import sys
import time
from typing import Callable, Optional
import urllib.error
import urllib.parse
import urllib.request

LOG = logging.getLogger("fognas-nas-failover")

_CF_API_BASE = "https://api.cloudflare.com/client/v4"
_FQDN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_TUNNEL_TARGET_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.cfargotunnel\.com$"
)
_ZONE_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class FailoverConfig:
    zone_id: str
    record_name: str
    primary_name: str
    primary_health_url: str
    primary_target: str
    secondary_name: str
    secondary_health_url: str
    secondary_target: str
    expected_body: str = "fognas-nas-ready"
    probe_interval_seconds: float = 15.0
    probe_timeout_seconds: float = 6.0
    fail_threshold: int = 3
    recover_threshold: int = 6
    cooldown_seconds: float = 60.0
    dry_run: bool = False
    state_file: Optional[Path] = None

    def validate(self) -> None:
        if not _ZONE_ID_RE.fullmatch(self.zone_id):
            raise ValueError("Invalid Cloudflare zone_id (expected 32 lowercase hex chars)")
        if not _FQDN_RE.fullmatch(self.record_name):
            raise ValueError(f"Invalid record_name FQDN: {self.record_name!r}")
        for label, target in (("primary", self.primary_target), ("secondary", self.secondary_target)):
            if not _TUNNEL_TARGET_RE.fullmatch(target):
                raise ValueError(f"Invalid {label} tunnel target (expected <uuid>.cfargotunnel.com)")
        if self.primary_target == self.secondary_target:
            raise ValueError("Primary and secondary tunnel targets must differ")
        for label, url in (("primary", self.primary_health_url), ("secondary", self.secondary_health_url)):
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment:
                raise ValueError(f"Invalid {label} health URL (strict https:// without query/fragment required)")
        if self.fail_threshold < 1 or self.recover_threshold < 1:
            raise ValueError("fail_threshold and recover_threshold must be >= 1")
        if self.probe_interval_seconds < 1.0 or self.probe_timeout_seconds < 1.0:
            raise ValueError("probe_interval_seconds and probe_timeout_seconds must be >= 1.0")


@dataclass(frozen=True)
class ProbeResult:
    healthy: bool
    status_code: int
    detail: str
    latency_ms: int


def probe_health_url(url: str, *, expected_body: str, timeout: float = 6.0) -> ProbeResult:
    started = time.monotonic()
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "text/plain",
            "Cache-Control": "no-cache",
            "User-Agent": "fognas-nas-failover/1.0",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _RejectRedirects(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = int(resp.status)
            body = resp.read(256).decode("utf-8", errors="replace").strip()
            ms = int((time.monotonic() - started) * 1000)
            if code == 200 and body == expected_body:
                return ProbeResult(True, code, "ok", ms)
            return ProbeResult(False, code, f"unexpected status={code} body={body[:40]!r}", ms)
    except urllib.error.HTTPError as exc:
        ms = int((time.monotonic() - started) * 1000)
        return ProbeResult(False, int(exc.code), f"http_{exc.code}", ms)
    except Exception as exc:
        ms = int((time.monotonic() - started) * 1000)
        return ProbeResult(False, 0, f"{type(exc).__name__}", ms)


class CloudflareDnsClient:
    def __init__(self, *, zone_id: str, api_token: str, timeout: float = 10.0) -> None:
        self.zone_id = zone_id
        self._token = api_token.strip()
        if not self._token:
            raise ValueError("Cloudflare DNS API token is empty")
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> dict:
        url = f"{_CF_API_BASE}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": "fognas-nas-failover/1.0",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _RejectRedirects(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read(512).decode("utf-8", errors="replace")
            raise RuntimeError(f"Cloudflare API {method} {path} failed HTTP {exc.code}: {raw[:200]}") from None
        except Exception as exc:
            raise RuntimeError(f"Cloudflare API {method} {path} error: {type(exc).__name__}") from None
        if not isinstance(parsed, dict) or not parsed.get("success"):
            errors = parsed.get("errors") if isinstance(parsed, dict) else None
            raise RuntimeError(f"Cloudflare API {method} {path} rejected: {errors}")
        return parsed

    def get_cname_record(self, record_name: str) -> Optional[dict]:
        query = urllib.parse.urlencode({"type": "CNAME", "name": record_name})
        data = self._request("GET", f"/zones/{self.zone_id}/dns_records?{query}")
        results = data.get("result") or []
        return results[0] if results else None

    def set_proxied_cname(self, *, record_name: str, target: str, record_id: Optional[str] = None) -> dict:
        payload = {
            "type": "CNAME",
            "name": record_name,
            "content": target,
            "proxied": True,
            "ttl": 1,
            "comment": "Managed by fognas-nas-failover (zero-cost dual tunnel failover)",
        }
        if record_id:
            data = self._request("PATCH", f"/zones/{self.zone_id}/dns_records/{record_id}", payload)
        else:
            data = self._request("POST", f"/zones/{self.zone_id}/dns_records", payload)
        return data["result"]


class FailoverController:
    def __init__(
        self,
        config: FailoverConfig,
        dns_client: CloudflareDnsClient,
        *,
        probe_fn: Callable[[str], ProbeResult] | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        config.validate()
        self.config = config
        self.dns = dns_client
        self.probe_fn = probe_fn or (
            lambda url: probe_health_url(
                url,
                expected_body=config.expected_body,
                timeout=config.probe_timeout_seconds,
            )
        )
        self.clock = clock_fn

        self.record_id: Optional[str] = None
        self.active_side: Optional[str] = None
        self.active_target: Optional[str] = None
        self.primary_fail_streak = 0
        self.primary_ok_streak = 0
        self.secondary_fail_streak = 0
        self.last_switch_monotonic: Optional[float] = None
        self.switch_count = 0

    def sync_from_dns(self) -> Optional[str]:
        rec = self.dns.get_cname_record(self.config.record_name)
        if rec is None:
            self.record_id = None
            self.active_side = None
            self.active_target = None
            return None
        self.record_id = str(rec.get("id") or "") or None
        content = str(rec.get("content") or "").strip().lower().rstrip(".")
        self.active_target = content or None
        if content == self.config.primary_target:
            self.active_side = self.config.primary_name
        elif content == self.config.secondary_target:
            self.active_side = self.config.secondary_name
        else:
            self.active_side = None
        return self.active_side

    def _cooldown_active(self, now: float) -> bool:
        if self.last_switch_monotonic is None:
            return False
        return (now - self.last_switch_monotonic) < self.config.cooldown_seconds

    def _switch_to(self, side: str, target: str, reason: str, now: float) -> bool:
        if self.active_side == side and self.active_target == target and self.record_id:
            return False
        if self.config.dry_run:
            LOG.info("[DRY-RUN] Would switch %s -> %s (%s): %s", self.config.record_name, side, target, reason)
            self.active_side = side
            self.active_target = target
            self.last_switch_monotonic = now
            self.switch_count += 1
            return True
        rec = self.dns.set_proxied_cname(
            record_name=self.config.record_name,
            target=target,
            record_id=self.record_id,
        )
        self.record_id = str(rec.get("id") or self.record_id or "") or None
        self.active_side = side
        self.active_target = target
        self.last_switch_monotonic = now
        self.switch_count += 1
        LOG.warning("Switched %s -> %s (%s): %s", self.config.record_name, side, target, reason)
        return True

    def _write_state(self, primary_res: ProbeResult, secondary_res: ProbeResult, action: str) -> None:
        if self.config.state_file is None:
            return
        payload = {
            "updated_at_unix": int(time.time()),
            "record_name": self.config.record_name,
            "active_side": self.active_side,
            "active_target": self.active_target,
            "primary": {
                "name": self.config.primary_name,
                "healthy": primary_res.healthy,
                "status_code": primary_res.status_code,
                "detail": primary_res.detail,
                "latency_ms": primary_res.latency_ms,
                "fail_streak": self.primary_fail_streak,
                "ok_streak": self.primary_ok_streak,
            },
            "secondary": {
                "name": self.config.secondary_name,
                "healthy": secondary_res.healthy,
                "status_code": secondary_res.status_code,
                "detail": secondary_res.detail,
                "latency_ms": secondary_res.latency_ms,
                "fail_streak": self.secondary_fail_streak,
            },
            "switch_count": self.switch_count,
            "last_action": action,
        }
        try:
            self.config.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.config.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.config.state_file)
        except OSError as exc:
            LOG.warning("Could not write status file: %s", type(exc).__name__)

    def step(self) -> str:
        now = self.clock()
        if self.active_side is None and self.record_id is None:
            try:
                self.sync_from_dns()
            except Exception as exc:
                LOG.error("DNS state sync failed: %s", exc)

        primary_res = self.probe_fn(self.config.primary_health_url)
        secondary_res = self.probe_fn(self.config.secondary_health_url)

        if primary_res.healthy:
            self.primary_fail_streak = 0
            self.primary_ok_streak += 1
        else:
            self.primary_ok_streak = 0
            self.primary_fail_streak += 1

        if secondary_res.healthy:
            self.secondary_fail_streak = 0
        else:
            self.secondary_fail_streak += 1

        action = "hold"

        if self.active_side is None:
            if primary_res.healthy:
                self._switch_to(self.config.primary_name, self.config.primary_target, "initial_bind_primary", now)
                action = f"init_{self.config.primary_name}"
            elif secondary_res.healthy:
                self._switch_to(
                    self.config.secondary_name,
                    self.config.secondary_target,
                    "initial_bind_secondary_primary_down",
                    now,
                )
                action = f"init_{self.config.secondary_name}"
            else:
                LOG.warning("Both primary and secondary probes unhealthy; waiting before creating CNAME")
                action = "both_down_uninitialized"
        elif self.active_side == self.config.primary_name:
            if not primary_res.healthy:
                if self.primary_fail_streak >= self.config.fail_threshold:
                    if not secondary_res.healthy:
                        LOG.warning(
                            "Primary (%s) down (%d fails) AND secondary (%s) also down; holding current CNAME",
                            self.config.primary_name,
                            self.primary_fail_streak,
                            self.config.secondary_name,
                        )
                        action = "both_down_hold"
                    elif self._cooldown_active(now):
                        action = "cooldown_hold"
                    else:
                        self._switch_to(
                            self.config.secondary_name,
                            self.config.secondary_target,
                            f"primary_failed_{self.primary_fail_streak}_times",
                            now,
                        )
                        action = f"failover_to_{self.config.secondary_name}"
                else:
                    action = "primary_degraded_counting"
        elif self.active_side == self.config.secondary_name:
            if not secondary_res.healthy and primary_res.healthy:
                if self._cooldown_active(now):
                    action = "cooldown_hold"
                else:
                    self._switch_to(
                        self.config.primary_name,
                        self.config.primary_target,
                        "secondary_down_primary_healthy",
                        now,
                    )
                    action = f"emergency_failback_to_{self.config.primary_name}"
            elif primary_res.healthy and self.primary_ok_streak >= self.config.recover_threshold:
                if self._cooldown_active(now):
                    action = "cooldown_hold"
                else:
                    self._switch_to(
                        self.config.primary_name,
                        self.config.primary_target,
                        f"primary_recovered_{self.primary_ok_streak}_checks",
                        now,
                    )
                    action = f"failback_to_{self.config.primary_name}"
            elif not primary_res.healthy and not secondary_res.healthy:
                LOG.warning("Both secondary and primary probes unhealthy; holding current CNAME")
                action = "both_down_hold"

        LOG.info(
            "active=%s primary(%s)=%s(%dms) secondary(%s)=%s(%dms) action=%s",
            self.active_side or "none",
            self.config.primary_name,
            "up" if primary_res.healthy else primary_res.detail,
            primary_res.latency_ms,
            self.config.secondary_name,
            "up" if secondary_res.healthy else secondary_res.detail,
            secondary_res.latency_ms,
            action,
        )
        self._write_state(primary_res, secondary_res, action)
        return action


def _load_token(token_file_arg: str) -> str:
    candidates = []
    if token_file_arg:
        candidates.append(Path(token_file_arg))
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY", "").strip()
    if cred_dir:
        candidates.append(Path(cred_dir) / "cf-dns-token")
    env_file = os.environ.get("FOGNAS_CF_TOKEN_FILE", "").strip()
    if env_file:
        candidates.append(Path(env_file))
    for path in candidates:
        if path.is_file():
            return path.read_text(encoding="utf-8-sig").strip()
    raise ValueError("Cloudflare DNS token file not found (set CREDENTIALS_DIRECTORY or FOGNAS_CF_TOKEN_FILE)")


def _config_from_env(args: argparse.Namespace) -> FailoverConfig:
    runtime_dir = os.environ.get("RUNTIME_DIRECTORY", "").strip()
    state_path = (
        Path(args.state_file)
        if args.state_file
        else (Path(runtime_dir) / "status.json" if runtime_dir else None)
    )
    return FailoverConfig(
        zone_id=os.environ["FOGNAS_CF_ZONE_ID"].strip().lower(),
        record_name=os.environ.get("FOGNAS_CF_RECORD_NAME", "nas.fogidc.com").strip().lower(),
        primary_name=os.environ.get("FOGNAS_PRIMARY_NAME", "cn").strip().lower(),
        primary_health_url=os.environ["FOGNAS_PRIMARY_HEALTH_URL"].strip(),
        primary_target=os.environ["FOGNAS_PRIMARY_TARGET"].strip().lower().rstrip("."),
        secondary_name=os.environ.get("FOGNAS_SECONDARY_NAME", "us").strip().lower(),
        secondary_health_url=os.environ["FOGNAS_SECONDARY_HEALTH_URL"].strip(),
        secondary_target=os.environ["FOGNAS_SECONDARY_TARGET"].strip().lower().rstrip("."),
        expected_body=os.environ.get("FOGNAS_EXPECTED_BODY", "fognas-nas-ready").strip(),
        probe_interval_seconds=float(os.environ.get("FOGNAS_PROBE_INTERVAL", "15")),
        probe_timeout_seconds=float(os.environ.get("FOGNAS_PROBE_TIMEOUT", "6")),
        fail_threshold=int(os.environ.get("FOGNAS_FAIL_THRESHOLD", "3")),
        recover_threshold=int(os.environ.get("FOGNAS_RECOVER_THRESHOLD", "6")),
        cooldown_seconds=float(os.environ.get("FOGNAS_COOLDOWN_SECONDS", "60")),
        dry_run=bool(args.dry_run),
        state_file=state_path,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", default="")
    parser.add_argument("--state-file", default="")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = _config_from_env(args)
        token = _load_token(args.token_file)
        client = CloudflareDnsClient(zone_id=config.zone_id, api_token=token)
        controller = FailoverController(config, client)
    except Exception as exc:
        LOG.error("Configuration error: %s", exc)
        return 2

    stop = False

    def _handle_signal(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        controller.sync_from_dns()
        LOG.info(
            "Started monitor for %s (initial active=%s, primary=%s, secondary=%s, dry_run=%s)",
            config.record_name,
            controller.active_side or "none",
            config.primary_name,
            config.secondary_name,
            config.dry_run,
        )
    except Exception as exc:
        LOG.warning("Initial DNS sync failed (will retry on loop): %s", exc)

    while not stop:
        try:
            controller.step()
        except Exception as exc:
            LOG.error("Failover check failed: %s", exc)
        if args.once:
            break
        deadline = time.monotonic() + config.probe_interval_seconds
        while not stop and time.monotonic() < deadline:
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
