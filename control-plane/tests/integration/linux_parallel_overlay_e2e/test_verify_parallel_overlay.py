from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).with_name("verify_parallel_overlay.py")
SPEC = importlib.util.spec_from_file_location("parallel_overlay_verifier", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)


def _observe(monkeypatch, *, control: str, addrs: list[str]) -> None:
    json = __import__("json")

    def docker(_container: str, *command: str) -> str:
        if command[-2:] == ("debug", "prefs"):
            return json.dumps({"ControlURL": control})
        if command[-2:] == ("status", "--json"):
            return json.dumps(
                {"BackendState": "Running", "Self": {"ID": "1", "Addrs": addrs}}
            )
        return "vpsaggregation-overlay\n"

    monkeypatch.setattr(VERIFIER, "_docker", docker)
    clock = iter((0.0, 0.0, 31.0))
    monkeypatch.setattr(VERIFIER.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(VERIFIER.time, "sleep", lambda _seconds: None)


def test_managed_snapshot_distinguishes_control_binding_failure(monkeypatch):
    _observe(monkeypatch, control="https://headscale-a:8443", addrs=["172.31.249.10:41641"])

    with pytest.raises(VERIFIER.VerificationError, match="not bound to control plane B"):
        VERIFIER._managed_snapshot(
            "node", "vpsaggregation-overlay", "/run/managed.sock",
            "https://headscale-b:8443", "headscale-b", "https://control/health",
            "/lab/ca.crt", "172.31.249.10",
        )


def test_managed_snapshot_distinguishes_missing_outer_endpoint(monkeypatch):
    _observe(monkeypatch, control="https://headscale-b:8443", addrs=["198.18.248.2:41641"])

    with pytest.raises(VERIFIER.VerificationError, match="outer NAT endpoint"):
        VERIFIER._managed_snapshot(
            "node", "vpsaggregation-overlay", "/run/managed.sock",
            "https://headscale-b:8443", "headscale-b", "https://control/health",
            "/lab/ca.crt", "172.31.249.10",
        )
