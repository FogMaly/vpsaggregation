"""Pytest entrypoints for smoke scripts that do not require shared services."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
@pytest.mark.parametrize(
    "script_name,success_marker",
    [
        ("test_agent_file_transfer.py", "agent_file_transfer_ok"),
        ("test_consumer_report.py", "consumer_report_ok"),
        ("test_consumer_worker.py", "consumer_worker_ok"),
        ("test_transfer_config.py", "transfer_config_ok"),
    ],
)
def test_service_free_smoke_script(script_name: str, success_marker: str) -> None:
    env = os.environ.copy()
    # Importing application settings should never point a smoke test at a real DB.
    env["CP_ENVIRONMENT"] = "test"
    env["CP_DB_URL"] = "postgresql+asyncpg://postgres:postgres@127.0.0.1:1/vpsagg_test"
    result = subprocess.run(
        [sys.executable, str(CONTROL_PLANE_ROOT / "tests" / "smoke" / script_name)],
        cwd=CONTROL_PLANE_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, (
        f"{script_name} failed with exit code {result.returncode}\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert success_marker in result.stdout
