"""Regression tests for scripts/release_platform.py (D14 idle check & script rendering)."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "release_platform.py"


def _load_release_module():
    spec = importlib.util.spec_from_file_location("release_platform", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_d14_idle_pattern_matches_transfer_id_routes_and_ignores_idle_polls():
    mod = _load_release_module()
    pat = re.compile(mod.IDLE_ACTIVITY_PATTERN)

    # Must match active transfer traffic (including transfer_id path segment)
    busy_samples = [
        'POST /api/relay-v2/init HTTP/1.1" 200',
        'POST /api/relay-v2/r2_6d9cd43751dfcb5c0595/chunks-ready HTTP/1.1" 200',
        'POST /api/relay-v2/r2_6d9cd43751dfcb5c0595/complete HTTP/1.1" 200',
        'POST /api/desktop/relay-v2/r2_abc123/chunks-ready HTTP/1.1" 200',
        'POST /api/desktop/relay-v2/r2_abc123/complete HTTP/1.1" 200',
        'POST /api/relay-v2/transfers/f2_5de23a2eb6ea99e2ddec/start HTTP/1.1" 200',
        'POST /api/relay-v2/transfers/f2_5de23a2eb6ea99e2ddec/heartbeat HTTP/1.1" 200',
    ]
    for line in busy_samples:
        assert pat.search(line), f"Expected busy pattern to match: {line}"

    # Must NOT match routine idle polling
    idle_samples = [
        'GET /api/relay-v2/pending?consumer_id=fs-cn-synology-sa6400&worker_id=x&limit=1000&paused=false HTTP/1.1" 200',
        'GET /api/relay-v2/send-pending?consumer_id=fs-cn-synology-sa6400&limit=1000 HTTP/1.1" 200',
        'GET /api/relay-v2/sessions HTTP/1.1" 200',
        'GET /api/clients/self/commands/next?wait_seconds=25 HTTP/1.1" 204',
    ]
    for line in idle_samples:
        assert not pat.search(line), f"Unexpected busy match for idle poll: {line}"


def test_rendered_remote_script_uses_live_sessions_not_retired_download_plans():
    mod = _load_release_module()
    rendered = mod.render_remote_script(
        apply=False,
        stamp="20261206T000000Z",
        remote_pkg="/tmp/test.tar.gz",
        pkg_sha256="a" * 64,
        provider_sha256="b" * 64,
        idle_window_seconds=180,
        delete_empty_p0_backup=False,
    )
    assert "SELECT count(*) FROM download_plans" not in rendered
    assert "http://127.0.0.1:34011/api/relay-v2/sessions" in rendered
    assert "if not api_key:" in rendered
    assert "CP_API_API_KEYS missing in /opt/vpsaggregation/.env" in rendered
    assert repr(mod.IDLE_ACTIVITY_PATTERN) in rendered
