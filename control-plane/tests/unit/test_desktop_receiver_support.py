from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from app.agent.consumer_downloader import (
    _output_path,
    _should_use_public_ca_for_url,
    sanitize_output_filename,
)
from app.api.routes.transfers import get_provider_ca_bundle
from app.core.config import settings
from app.core.principal import NodePrincipal


def test_sanitize_output_filename_guards_traversal_and_windows_reserved_names() -> None:
    assert sanitize_output_filename("10.zip") == "10.zip"
    assert sanitize_output_filename("../../secret/pikpak-10.zip") == "pikpak-10.zip"
    assert sanitize_output_filename(r"F:\sp\pikpak\10:bad*name?.zip") == "10_bad_name_.zip"
    assert sanitize_output_filename("CON.txt") == "_CON.txt"
    assert sanitize_output_filename("   ..   ") is None
    assert sanitize_output_filename(None) is None


def test_output_path_preserves_real_filename_and_deduplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content_hash = "sha256:" + "a" * 64
    plan = {"file_name": "10.zip"}

    # Default keeps legacy content-addressed name for Synology script compatibility.
    monkeypatch.delenv("VPSAGG_PRESERVE_FILENAME", raising=False)
    default_path = _output_path(plan, tmp_path, content_hash, full_file=True)
    assert default_path.name == f"sha256_{'a' * 64}"

    # Opt-in VPSAGG_PRESERVE_FILENAME=1 restores sanitized filename with dedup.
    monkeypatch.setenv("VPSAGG_PRESERVE_FILENAME", "1")
    first = _output_path(plan, tmp_path, content_hash, full_file=True)
    assert first.name == "10.zip"
    first.write_bytes(b"existing")

    second = _output_path(plan, tmp_path, content_hash, full_file=True)
    assert second.name == "10 (1).zip"

    # Without file_name, legacy content-addressed name is preserved even when enabled.
    legacy = _output_path({}, tmp_path, content_hash, full_file=True)
    assert legacy.name == f"sha256_{'a' * 64}"


@pytest.mark.asyncio
async def test_provider_ca_endpoint_serves_public_pem_and_rejects_private_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    principal = SimpleNamespace(node_id="fs-win-test")

    monkeypatch.setattr(settings.transfer, "provider_ca_file", "")
    with pytest.raises(HTTPException) as missing_exc:
        await get_provider_ca_bundle(Response(), principal)
    assert missing_exc.value.status_code == 404

    bad_file = tmp_path / "bad.pem"
    bad_file.write_text("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n", encoding="utf-8")
    monkeypatch.setattr(settings.transfer, "provider_ca_file", str(bad_file))
    with pytest.raises(HTTPException) as bad_exc:
        await get_provider_ca_bundle(Response(), principal)
    assert bad_exc.value.status_code == 500

    good_file = tmp_path / "provider-ca.pem"
    pem = "-----BEGIN CERTIFICATE-----\nMIIBTEST\n-----END CERTIFICATE-----\n"
    good_file.write_text(pem, encoding="utf-8")
    monkeypatch.setattr(settings.transfer, "provider_ca_file", str(good_file))
    resp = Response()
    payload = await get_provider_ca_bundle(resp, principal)
    assert payload["ca_pem"] == pem
    assert payload["sha256"].startswith("sha256:")
    assert resp.headers["Cache-Control"] == "no-store"


def test_public_ca_trust_is_strictly_scoped_to_control_plane_relay_blob(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VPSAGG_CONTROL_URL", raising=False)
    monkeypatch.delenv("VPSAGG_PUBLIC_RELAY_HOSTS", raising=False)

    # Overseas Provider VPS IP-SAN endpoints MUST stay strictly pinned to private Provider CA
    assert _should_use_public_ca_for_url("https://154.40.36.86:18444/agent/files/sha256:abc") is False
    assert _should_use_public_ca_for_url("https://154.40.36.86/api/desktop/blob/sha256%3Aabc") is False
    assert _should_use_public_ca_for_url("https://v.fogidc.com/agent/files/sha256:abc") is False

    # Control-plane relay blob URL on v.fogidc.com uses public CA
    assert _should_use_public_ca_for_url("https://v.fogidc.com/api/desktop/blob/sha256%3Aabc") is True

    # Arbitrary third-party host is rejected
    assert _should_use_public_ca_for_url("https://evil.example.com/api/desktop/blob/sha256%3Aabc") is False

    # A configured control-plane host is added to the relay domain, not swapped
    # for it: the Synology reaches the control plane by IP while relay blob URLs
    # use v.fogidc.com.
    monkeypatch.setenv("VPSAGG_CONTROL_URL", "https://154.40.36.86/api")
    assert _should_use_public_ca_for_url("https://v.fogidc.com/api/desktop/blob/sha256%3Aabc") is True
    assert _should_use_public_ca_for_url("https://154.40.36.86/api/desktop/blob/sha256%3Aabc") is False
    monkeypatch.setenv("VPSAGG_CONTROL_URL", "https://cp.custom.example")
    assert _should_use_public_ca_for_url("https://cp.custom.example/api/desktop/blob/sha256%3Aabc") is True
    assert _should_use_public_ca_for_url("https://v.fogidc.com/api/desktop/blob/sha256%3Aabc") is True
    assert _should_use_public_ca_for_url("https://evil.example.com/api/desktop/blob/sha256%3Aabc") is False
