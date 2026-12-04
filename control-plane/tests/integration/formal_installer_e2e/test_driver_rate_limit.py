from __future__ import annotations

import importlib.util
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("driver.py")
SPEC = importlib.util.spec_from_file_location("formal_installer_driver", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
DRIVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DRIVER)


def test_rate_limit_targets_default_tun_without_namespace(monkeypatch):
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(DRIVER, "_docker", lambda *args: calls.append(args))

    DRIVER._apply_transfer_rate_limit("node")

    assert calls == [
        (
            "exec", "node", "tc", "qdisc", "replace", "dev", "tailscale0",
            "root", "tbf", "rate", "8mbit", "burst", "64kb", "latency", "400ms",
        )
    ]


def test_rate_limit_targets_managed_tun_inside_namespace(monkeypatch):
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(DRIVER, "_docker", lambda *args: calls.append(args))

    DRIVER._apply_transfer_rate_limit("node", namespace="vpsaggregation-overlay")

    assert calls == [
        (
            "exec", "node", "ip", "netns", "exec", "vpsaggregation-overlay",
            "tc", "qdisc", "replace", "dev", "vpsagg0", "root", "tbf", "rate",
            "8mbit", "burst", "64kb", "latency", "400ms",
        )
    ]
