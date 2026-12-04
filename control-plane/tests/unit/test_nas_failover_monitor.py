from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

_MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "deploy"
    / "data-path"
    / "nas-access"
    / "nas_failover_monitor.py"
)
_SPEC = importlib.util.spec_from_file_location("nas_failover_monitor", _MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
sys.modules["nas_failover_monitor"] = mod
_SPEC.loader.exec_module(mod)


CN_TARGET = "11111111-2222-3333-4444-555555555555.cfargotunnel.com"
US_TARGET = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.cfargotunnel.com"
ZONE_ID = "0123456789abcdef0123456789abcdef"


class _FakeDnsClient:
    def __init__(self, initial_target: str | None = CN_TARGET) -> None:
        self.record = (
            {
                "id": "rec_001",
                "type": "CNAME",
                "name": "nas.fogidc.com",
                "content": initial_target,
                "proxied": True,
                "ttl": 1,
            }
            if initial_target
            else None
        )
        self.writes: list[tuple[str, str | None]] = []

    def get_cname_record(self, record_name: str):
        return self.record

    def set_proxied_cname(self, *, record_name: str, target: str, record_id: str | None = None):
        self.writes.append((target, record_id))
        self.record = {
            "id": record_id or "rec_new",
            "type": "CNAME",
            "name": record_name,
            "content": target,
            "proxied": True,
            "ttl": 1,
        }
        return self.record


def _make_config(tmp_path: Path, **overrides) -> mod.FailoverConfig:
    base = dict(
        zone_id=ZONE_ID,
        record_name="nas.fogidc.com",
        primary_name="cn",
        primary_health_url="https://nas-cn.fogidc.com/_access/healthz",
        primary_target=CN_TARGET,
        secondary_name="us",
        secondary_health_url="https://nas-us.fogidc.com/_access/healthz",
        secondary_target=US_TARGET,
        fail_threshold=3,
        recover_threshold=6,
        cooldown_seconds=60.0,
        state_file=tmp_path / "status.json",
    )
    base.update(overrides)
    return mod.FailoverConfig(**base)


def test_failover_hysteresis_cooldown_double_down_and_failback(tmp_path: Path) -> None:
    now = [1000.0]
    probes = {
        "https://nas-cn.fogidc.com/_access/healthz": mod.ProbeResult(True, 200, "ok", 25),
        "https://nas-us.fogidc.com/_access/healthz": mod.ProbeResult(True, 200, "ok", 45),
    }
    dns = _FakeDnsClient(CN_TARGET)
    ctrl = mod.FailoverController(
        _make_config(tmp_path),
        dns,
        probe_fn=lambda url: probes[url],
        clock_fn=lambda: now[0],
    )
    assert ctrl.sync_from_dns() == "cn"
    assert ctrl.step() == "hold"
    assert dns.writes == []

    # 1st & 2nd CN failures must NOT trigger premature failover
    probes["https://nas-cn.fogidc.com/_access/healthz"] = mod.ProbeResult(False, 502, "http_502", 80)
    now[0] += 15
    assert ctrl.step() == "primary_degraded_counting"
    now[0] += 15
    assert ctrl.step() == "primary_degraded_counting"
    assert dns.writes == []

    # If BOTH CN and US fail on 3rd check, hold current CNAME (no thrashing)
    probes["https://nas-us.fogidc.com/_access/healthz"] = mod.ProbeResult(False, 502, "http_502", 90)
    now[0] += 15
    assert ctrl.step() == "both_down_hold"
    assert dns.writes == []

    # Once US is healthy while CN is still down (>=3 fails), switch CNAME to US
    probes["https://nas-us.fogidc.com/_access/healthz"] = mod.ProbeResult(True, 200, "ok", 40)
    now[0] += 15
    assert ctrl.step() == "failover_to_us"
    assert ctrl.active_side == "us"
    assert dns.writes == [(US_TARGET, "rec_001")]

    # CN recovers: must require 6 consecutive passes AND respect 60s cooldown
    probes["https://nas-cn.fogidc.com/_access/healthz"] = mod.ProbeResult(True, 200, "ok", 30)
    for _ in range(5):
        now[0] += 5
        assert ctrl.step() == "hold"
    assert len(dns.writes) == 1

    # 6th pass happens at +30s (still within 60s cooldown)
    now[0] += 5
    assert ctrl.step() == "cooldown_hold"
    assert len(dns.writes) == 1

    # After cooldown expires, failback to CN succeeds
    now[0] += 40
    assert ctrl.step() == "failback_to_cn"
    assert ctrl.active_side == "cn"
    assert dns.writes[-1] == (CN_TARGET, "rec_001")
    assert (tmp_path / "status.json").is_file()


def test_failover_config_validation_rejects_non_tunnel_targets_and_http(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cfargotunnel.com"):
        _make_config(tmp_path, primary_target="140.210.12.189").validate()

    with pytest.raises(ValueError, match="https://"):
        _make_config(tmp_path, primary_health_url="http://nas-cn.fogidc.com/_access/healthz").validate()

    with pytest.raises(ValueError, match="differ"):
        _make_config(tmp_path, secondary_target=CN_TARGET).validate()
