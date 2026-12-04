"""Process-start release evidence for production read-back."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path


RELEASE_ID = os.getenv("VPSAGG_RELEASE_ID", "20261203.0052.1")
SCHEMA_REVISION = "20261203_0052"
PROCESS_STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")


def compute_runtime_source_sha256() -> str:
    """Hash the exact control-plane Python sources visible at process start."""
    control_plane_root = Path(__file__).resolve().parents[2]
    candidates = [control_plane_root / "main.py"]
    candidates.extend(sorted((control_plane_root / "app").rglob("*.py")))
    # Include every migration in the release fingerprint.  A running process
    # must be able to prove which schema transition set it was built with.
    candidates.extend((control_plane_root / "alembic" / "versions").glob("*.py"))

    digest = hashlib.sha256()
    for path in sorted(set(candidates), key=lambda item: item.as_posix()):
        relative = path.relative_to(control_plane_root).as_posix().encode("utf-8")
        payload = path.read_bytes()
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


# Capture this once. Editing files underneath a running process must not make
# an old process claim the fingerprint of a release it never imported.
RUNTIME_SOURCE_SHA256 = compute_runtime_source_sha256()


def release_metadata() -> dict[str, str]:
    """Return non-secret evidence identifying the exact running process.

    Build/deployment systems may provide the optional values below.  They are
    deliberately read once from allowlisted scalar variables and never include
    the process environment or credential material in health responses.
    """
    return {
        "release_id": RELEASE_ID,
        "schema_revision": SCHEMA_REVISION,
        "runtime_source_sha256": RUNTIME_SOURCE_SHA256,
        "process_started_at": PROCESS_STARTED_AT,
        "git_commit": os.getenv("VPSAGG_GIT_COMMIT", "unknown"),
        "artifact_digest": os.getenv("VPSAGG_ARTIFACT_DIGEST", RUNTIME_SOURCE_SHA256),
        "config_revision": os.getenv("VPSAGG_CONFIG_REVISION", "unknown"),
        "worker_registry_revision": os.getenv(
            "VPSAGG_WORKER_REGISTRY_REVISION", "unknown"
        ),
        "agent_protocol_min": os.getenv("VPSAGG_AGENT_PROTOCOL_MIN", "unknown"),
        "agent_protocol_max": os.getenv("VPSAGG_AGENT_PROTOCOL_MAX", "unknown"),
        "build_time": os.getenv("VPSAGG_BUILD_TIME", "unknown"),
        "deployed_at": os.getenv("VPSAGG_DEPLOYED_AT", "unknown"),
    }
