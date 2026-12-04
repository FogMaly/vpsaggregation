"""The test entrypoint must not inherit deployment settings from repository dotenv files."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[2]


def test_disable_env_files_uses_defaults_and_explicit_environment_only() -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CP_", "VPSAGG_"))
    }
    environment.update(
        {
            "VPSAGG_DISABLE_ENV_FILES": "1",
            "CP_ENVIRONMENT": "test",
            "CP_API_PORT": "34999",
        }
    )
    script = """
import json
from app.core.config import settings
from app.core.network_domain_config import network_domain_settings
from app.core.overlay_config import overlay_settings

print(json.dumps({
    "environment": settings.environment,
    "api_port": settings.api.port,
    "api_keys": settings.api.api_keys,
    "database_url": settings.database.url,
    "overlay_provider": overlay_settings.provider,
    "domain_automation": network_domain_settings.automation_enabled,
}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=CONTROL_PLANE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload == {
        "environment": "test",
        "api_port": 34999,
        "api_keys": "",
        "database_url": (
            "postgresql+asyncpg://postgres:change-me-in-env@127.0.0.1:5432/"
            "control_plane"
        ),
        "overlay_provider": "disabled",
        "domain_automation": False,
    }
