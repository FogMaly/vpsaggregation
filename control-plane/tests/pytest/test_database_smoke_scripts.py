"""Run the legacy DB smoke suite only against an explicit disposable database."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[2]
DATABASE_SCRIPTS = [
    "test_auto_plan.py",
    "test_core_flow.py",
    "test_failed_plan_retry.py",
    "test_file_search_request.py",
    "test_manual_plan_retry.py",
    "test_pending_reconcile.py",
    "test_provider_constraints.py",
    "test_provider_cooldown.py",
    "test_provider_global_reputation.py",
    "test_provider_profile.py",
    "test_provider_reputation.py",
    "test_provider_reputation_recovery.py",
    "test_provider_selection_consistency.py",
    "test_provider_sync.py",
    "test_resumable_transfer.py",
    "test_resource_pools.py",
    "test_search_availability.py",
    "test_storage_backend.py",
    "test_storage_connectors.py",
    "test_storage_empty_overview.py",
    "test_storage_overview.py",
    "test_transfer_candidates.py",
    "test_transfer_overview.py",
    "test_transfer_strategy.py",
]


def _test_database_url() -> str:
    raw_url = os.environ.get("VPSAGG_TEST_DATABASE_URL", "").strip()
    if not raw_url:
        pytest.skip("set VPSAGG_TEST_DATABASE_URL to run database smoke tests")

    url = make_url(raw_url)
    database_name = (url.database or "").lower()
    if "test" not in database_name:
        pytest.fail("VPSAGG_TEST_DATABASE_URL database name must contain 'test'")
    return raw_url


@pytest.mark.database
@pytest.mark.parametrize("script_name", DATABASE_SCRIPTS)
def test_database_smoke_script(script_name: str) -> None:
    env = os.environ.copy()
    # These subprocesses must never inherit a deployment .env.  Redis is used
    # by the legacy heartbeat path, so make its disposable endpoint explicit;
    # CI provides an unauthenticated Redis service and local runs may override
    # it with VPSAGG_TEST_REDIS_URL/PASSWORD.
    env["VPSAGG_DISABLE_ENV_FILES"] = "1"
    env["CP_ENVIRONMENT"] = "test"
    env["CP_DB_URL"] = _test_database_url()
    env["CP_REDIS_URL"] = os.environ.get(
        "VPSAGG_TEST_REDIS_URL", "redis://127.0.0.1:6379/0"
    )
    env["CP_REDIS_PASSWORD"] = os.environ.get("VPSAGG_TEST_REDIS_PASSWORD", "")
    # Keep the legacy script deterministic even when the checkout has a
    # production .env with independently generated credentials.
    env["CP_API_API_KEYS"] = "admin-smoke"
    env["CP_API_NODE_API_KEYS"] = "node-smoke"
    env["CP_API_LEGACY_NODE_REGISTRATION_ENABLED"] = "true"
    env["CP_PRIVILEGED_ACCESS_MODE"] = "independent"
    env["CP_PRIVILEGED_ACCESS_OWNER_USERNAME"] = ""
    env["CP_NETWORK_DOMAIN_EXPECTED_TARGET_IPS"] = "[]"
    # Production may pin a regional Provider allowlist in the checkout .env.
    # These legacy smoke cases generate random fixture Provider IDs, so they
    # must exercise the default scheduler policy instead of inheriting that
    # deployment-specific allowlist.
    env["CP_TRANSFER_RATE_POLICY_ENABLED"] = "true"
    env["CP_TRANSFER_PRIMARY_PROVIDER_IDS"] = ""
    env["CP_TRANSFER_FALLBACK_PROVIDER_IDS"] = ""
    env["CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY"] = "false"
    result = subprocess.run(
        [sys.executable, str(CONTROL_PLANE_ROOT / "tests" / "smoke" / script_name)],
        cwd=CONTROL_PLANE_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, (
        f"{script_name} failed with exit code {result.returncode}\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
