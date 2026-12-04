"""Tests for the bounded Overlay prerequisite audit command."""
from __future__ import annotations

import ast
from pathlib import Path


def test_overlay_prerequisite_audit_is_read_only_and_bounded() -> None:
    source = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / "queue_overlay_prerequisite_audit.py"
    ).read_text(encoding="utf-8")

    ast.parse(source)
    assert "timeout_seconds=20" in source
    assert '"control_plane_url": control_url()' in source
    assert "/var/lib/vpsaggregation-overlay-prerequisite/transaction-v3.json" in source
    assert 'comm == "tailscaled"' in source
    assert "subprocess" not in source
    for mutation in ("write_text(", "write_bytes(", "unlink(", "replace(", "rename("):
        assert mutation not in source
