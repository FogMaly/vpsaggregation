"""Distribution endpoints for the complete Linux node agent."""
from __future__ import annotations

import hashlib
import gzip
import io
import tarfile
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import Response

from app.api.routes.install import INSTALL_SCRIPT


router = APIRouter(tags=["install"])
REPO_ROOT = Path(__file__).resolve().parents[4]
AGENT_SOURCE_PATH = REPO_ROOT / "agent" / "vpsagg_agent.py"
AGENT_DATA_PLANE_PATH = REPO_ROOT / "agent" / "vpsagg_data_plane.py"
TRANSFER_FIXTURE_PATH = (
    REPO_ROOT / "control-plane" / "scripts" / "prepare_transfer_fixture.py"
)
_STARTUP_AGENT_BUNDLE: bytes | None = None


@lru_cache(maxsize=1)
def _agent_bundle() -> bytes:
    """Build a small, dependency-free runtime bundle for enrolled nodes.

    Only standard-library data-plane modules are included.  The archive is
    generated from the checked-out release and cached for the process lifetime;
    it never contains configuration, credentials, or repository metadata.
    """
    files = (
        (REPO_ROOT / "control-plane" / "app" / "agent" / "publication.py", "app/agent/publication.py"),
        (REPO_ROOT / "control-plane" / "app" / "__init__.py", "app/__init__.py"),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "__init__.py",
            "app/agent/__init__.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "data_endpoint_policy.py",
            "app/agent/data_endpoint_policy.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "tailscale_localapi.py",
            "app/agent/tailscale_localapi.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "library_path.py",
            "app/agent/library_path.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "provider_server.py",
            "app/agent/provider_server.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "provider_sync.py",
            "app/agent/provider_sync.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "consumer_downloader.py",
            "app/agent/consumer_downloader.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "consumer_worker.py",
            "app/agent/consumer_worker.py",
        ),
        (
            REPO_ROOT / "control-plane" / "app" / "agent" / "transfer_auth.py",
            "app/agent/transfer_auth.py",
        ),
        (AGENT_SOURCE_PATH, "vpsagg_agent.py"),
        (AGENT_DATA_PLANE_PATH, "vpsagg_data_plane.py"),
        (TRANSFER_FIXTURE_PATH, "prepare_transfer_fixture.py"),
    )
    # Keep the gzip header deterministic across API workers. ``tarfile`` uses
    # the current time for that outer header even when every tar member is
    # already normalized.
    tar_output = io.BytesIO()
    with tarfile.open(fileobj=tar_output, mode="w") as archive:
        for source, name in files:
            payload = source.read_bytes()
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = (
                0o755
                if name in {"vpsagg_data_plane.py", "prepare_transfer_fixture.py"}
                else 0o644
            )
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            archive.addfile(info, io.BytesIO(payload))
    return gzip.compress(tar_output.getvalue(), mtime=0)


def freeze_agent_bundle() -> str:
    """Freeze distribution bytes before the application can accept traffic."""
    global _STARTUP_AGENT_BUNDLE
    if _STARTUP_AGENT_BUNDLE is None:
        _STARTUP_AGENT_BUNDLE = _agent_bundle()
    return hashlib.sha256(_STARTUP_AGENT_BUNDLE).hexdigest()


def _frozen_agent_bundle() -> bytes:
    if _STARTUP_AGENT_BUNDLE is None:
        raise RuntimeError("agent distribution bundle was not frozen at startup")
    return _STARTUP_AGENT_BUNDLE


@router.get("/api/install-agent.sh")
async def install_complete_agent_script() -> Response:
    """Compatibility URL for the canonical ticket-aware node installer.

    The console historically linked to this path.  Serving a second installer
    here split enrollment from the control channel and made ticket-based QR
    commands fail before claim.  Keep one public installer implementation.
    """
    return Response(
        content=INSTALL_SCRIPT,
        media_type="text/x-shellscript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/agent/vpsagg_agent.py")
async def complete_agent_source() -> Response:
    try:
        source = AGENT_SOURCE_PATH.read_text(encoding="utf-8")
    except OSError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent distribution asset is unavailable",
        ) from None
    return Response(
        content=source,
        media_type="text/x-python; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/agent/bundle.tar.gz")
async def complete_agent_bundle() -> Response:
    payload = _frozen_agent_bundle()
    return Response(
        content=payload,
        media_type="application/gzip",
        headers={
            "Cache-Control": "no-store",
            "X-VPSAgg-Agent-Bundle-SHA256": hashlib.sha256(payload).hexdigest(),
        },
    )


@router.get("/api/agent/bundle.sha256")
async def complete_agent_bundle_checksum() -> Response:
    # This same-origin digest lets the installer address and verify the exact
    # bytes it downloaded.  It is not an independent signature, publisher
    # authentication, or rollback protection; those require an offline/public
    # verification key and signed release metadata.
    payload = _frozen_agent_bundle()
    digest = hashlib.sha256(payload).hexdigest()
    return Response(
        content=f"{digest}  vpsaggregation-agent.tar.gz\n",
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )
