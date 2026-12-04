from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from app.services.transfer_service import TransferService


@pytest.mark.asyncio
async def test_plan_candidates_include_advertised_overlay_and_relay_without_secrets() -> None:
    service = TransferService.__new__(TransferService)
    now = datetime.utcnow()
    identities = {
        "provider-a": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="101",
                state="bound",
                expires_at=now + timedelta(hours=1),
                dns_name="provider.mesh.internal.",
                addresses_json=json.dumps(["100.64.1.2", "fd7a:115c:a1e0::2"]),
                metadata_json=json.dumps(
                    {
                        "trust_domain": "default",
                        "trust_domain_source": "control_plane",
                    }
                ),
            ),
            SimpleNamespace(
                provider="headscale",
                provider_node_id="999",
                state="revoked",
                expires_at=None,
                dns_name="revoked.mesh.internal",
                addresses_json='["100.64.9.8"]',
                metadata_json="{}",
            ),
            SimpleNamespace(
                provider="headscale",
                provider_node_id="998",
                state="bound",
                expires_at=None,
                dns_name="other-domain.mesh.internal",
                addresses_json=json.dumps(["100.64.9.9"]),
                metadata_json=json.dumps(
                    {
                        "trust_domain": "other.example",
                        "trust_domain_source": "control_plane",
                    }
                ),
            ),
        ],
        "consumer-a": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="202",
                state="bound",
                expires_at=now + timedelta(hours=1),
                addresses_json='["100.64.1.3"]',
                metadata_json=json.dumps(
                    {
                        "trust_domain": "default",
                        "trust_domain_source": "control_plane",
                    }
                ),
            )
        ],
    }
    service.network_repo = SimpleNamespace(
        identities=AsyncMock(
            side_effect=lambda *, node_id, **_kwargs: identities[node_id]
        )
    )
    content_hash = "sha256:" + "a" * 64
    inventory = SimpleNamespace(
        metadata_json=json.dumps(
            {
                "endpoint_candidates": [
                    {
                        "url": f"https://relay.corp/data/{content_hash}",
                        "transport_mode": "tailscale_localapi",
                        "expected_provider_peer_id": "666",
                        "expected_address": "100.64.66.6",
                    },
                    {"url": f"https://1.1.1.1/data/{content_hash}", "path_type": "overlay"},
                    {
                        "url": f"http://100.64.66.6:18080/agent/files/{content_hash}",
                        "transport_mode": "tailscale_localapi",
                        "overlay_provider": "headscale",
                        "expected_provider_peer_id": "666",
                        "expected_consumer_peer_id": "202",
                        "expected_address": "100.64.66.6",
                    },
                    {"url": "https://user:secret@unsafe.invalid/file", "path_type": "public"},
                ]
            }
        ),
        endpoint_hint=f"https://provider.example/data/{content_hash}",
    )
    node = SimpleNamespace(node_id="provider-a", ip_address="203.0.113.20")

    candidates = await service._provider_endpoint_candidates(
        inventory,
        node,
        content_hash,
        consumer_id="consumer-a",
    )

    assert len(candidates) <= 8
    assert {item["path_type"] for item in candidates} >= {"advertised", "public", "overlay"}
    assert any("100.64.1.2" in item["url"] for item in candidates)
    assert any("[fd7a:115c:a1e0::2]" in item["url"] for item in candidates)
    assert candidates[0]["path_type"] == "overlay"
    assert candidates[0]["transport_mode"] == "tailscale_localapi"
    assert candidates[0]["transport_security"] == "wireguard"
    assert all("transport_security" in item for item in candidates)
    assert all(item["overlay_provider"] == "headscale" for item in candidates)
    assert all(item["expected_provider_peer_id"] == "101" for item in candidates)
    assert all(item["expected_consumer_peer_id"] == "202" for item in candidates)
    assert all(
        (item.get("transport_mode") == "tailscale_localapi")
        == (item.get("expected_address") in {"100.64.1.2", "fd7a:115c:a1e0::2"})
        for item in candidates
    )
    assert next(
        item for item in candidates if item["url"].startswith("https://relay.corp/")
    )["path_type"] == "advertised"
    assert next(
        item for item in candidates if item["url"].startswith("https://1.1.1.1/")
    )["path_type"] == "public"
    encoded = json.dumps(candidates)
    assert "user:secret" not in encoded
    assert "revoked.mesh.internal" not in encoded
    assert "100.64.9.9" not in encoded
    assert "100.64.66.6" not in encoded
    assert service.network_repo.identities.await_args_list == [
        call(node_id="provider-a", limit=32),
        call(node_id="consumer-a", limit=32),
    ]


@pytest.mark.asyncio
async def test_cross_node_loopback_candidates_fail_closed() -> None:
    service = TransferService.__new__(TransferService)
    identity_by_node = {
        "provider-a": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="101",
                state="bound",
                expires_at=None,
                addresses_json="[]",
                metadata_json="{}",
            )
        ],
        "consumer-b": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="202",
                state="bound",
                expires_at=None,
                addresses_json='["100.64.0.2"]',
                metadata_json="{}",
            )
        ],
    }
    service.network_repo = SimpleNamespace(
        identities=AsyncMock(
            side_effect=lambda *, node_id, **_kwargs: identity_by_node[node_id]
        )
    )
    content_hash = "sha256:" + "c" * 64
    inventory = SimpleNamespace(
        metadata_json=json.dumps(
            {
                "endpoint_candidates": [
                    {"url": f"http://127.0.0.1:18080/agent/files/{content_hash}", "path_type": "overlay"},
                    {"url": f"https://[::1]/agent/files/{content_hash}", "path_type": "public"},
                ]
            }
        ),
        endpoint_hint=None,
    )
    node = SimpleNamespace(node_id="provider-a", ip_address="127.0.0.1")

    with pytest.raises(RuntimeError, match="no safe data endpoint"):
        await service._provider_endpoint_candidates(
            inventory,
            node,
            content_hash,
            consumer_id="consumer-b",
        )

    local = await service._provider_endpoint_candidates(
        inventory,
        node,
        content_hash,
        consumer_id="provider-a",
    )
    assert {item["url"] for item in local} >= {
        f"http://127.0.0.1:18080/agent/files/{content_hash}",
        f"https://[::1]/agent/files/{content_hash}",
    }
    assert all(item["expected_provider_peer_id"] == "101" for item in local)
    assert all(item["expected_consumer_peer_id"] == "101" for item in local)
    assert all("transport_mode" not in item for item in local)


def test_default_provider_endpoint_brackets_ipv6_and_rejects_query_credentials() -> None:
    service = TransferService.__new__(TransferService)
    endpoint = service._provider_endpoint_for_host("fd7a:115c:a1e0::10", "sha256:" + "b" * 64)
    assert endpoint.startswith("http://[fd7a:115c:a1e0::10]:")
    assert service._endpoint_path_type(endpoint) == "overlay"
    assert service._safe_provider_endpoint(endpoint) is False
    assert service._safe_provider_endpoint("http://203.0.113.20:18080/file") is False
    assert service._safe_provider_endpoint("http://provider.mesh.internal:18080/file") is False
    assert service._safe_provider_endpoint("https://provider.example/file") is True
    assert service._safe_provider_endpoint(
        "http://127.0.0.1:18080/file", allow_loopback=False
    ) is False
    assert service._safe_provider_endpoint("https://user:pass@host.example/file") is False
    assert service._safe_provider_endpoint("https://host.example/file?token=secret") is False
