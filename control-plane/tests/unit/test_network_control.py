"""Tests for identity-bound enterprise network control resources."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.network import (
    NetworkIdentityBind,
    NetworkIdentityORM,
    NetworkLinkReport,
    NetworkPolicyCreate,
    NetworkPolicyRule,
    NetworkRouteCreate,
    NetworkServiceCreate,
    NetworkServiceUpdate,
    RelayRegionUpsert,
    RouteState,
)
from app.models.node import NodeORM
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.network_service import (
    NetworkAuthorizationError,
    NetworkConflictError,
    NetworkNotFoundError,
    NetworkService,
)


class NetworkControlServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all(
            [
                NodeORM(
                    node_id="node-a",
                    name="Node A",
                    ip_address="203.0.113.10",
                    region="JP",
                    status=NodeStatus.HEALTHY,
                ),
                NodeORM(
                    node_id="node-b",
                    name="Node B",
                    ip_address="203.0.113.11",
                    region="DE",
                    status=NodeStatus.HEALTHY,
                ),
            ]
        )
        await self.session.flush()
        self.service = NetworkService(
            NetworkRepository(self.session),
            NodeRepository(self.session),
            allow_unmanaged_route_advertisement=True,
        )

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_unmanaged_node_cannot_advertise_a_route(self) -> None:
        strict_service = NetworkService(
            NetworkRepository(self.session),
            NodeRepository(self.session),
        )
        with self.assertRaises(NetworkAuthorizationError):
            await strict_service.create_route(
                NetworkRouteCreate(
                    prefix="10.99.0.0/24",
                    site_id="site-unmanaged",
                    advertiser_node_id="node-a",
                )
            )

    async def test_enrollment_binding_is_scoped_verified_idempotent_and_unique(self) -> None:
        enrollment, token = await self.service.create_enrollment(
            node_id="node-a",
            provider="headscale",
            provider_key_id="17",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        payload = NetworkIdentityBind(
            provider="headscale",
            provider_node_id="101",
            dns_name="untrusted-client-name",
            addresses=["100.64.0.1"],
            enrollment_id=enrollment.enrollment_id,
            binding_token=token,
        )
        with self.assertRaises(NetworkAuthorizationError):
            await self.service.bind_identity(
                node_id="node-a", payload=payload, observed_provider_key_id="18"
            )

        bound = await self.service.bind_identity(
            node_id="node-a", payload=payload, observed_provider_key_id="17"
        )
        self.assertEqual(bound.node_id, "node-a")
        self.assertEqual(bound.provider_node_id, "101")
        repeated = await self.service.bind_identity(
            node_id="node-a", payload=payload, observed_provider_key_id="17"
        )
        self.assertEqual(repeated.identity_id, bound.identity_id)

        other_enrollment, other_token = await self.service.create_enrollment(
            node_id="node-b",
            provider="headscale",
            provider_key_id="19",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        with self.assertRaises(NetworkConflictError):
            await self.service.bind_identity(
                node_id="node-b",
                payload=payload.model_copy(
                    update={
                        "enrollment_id": other_enrollment.enrollment_id,
                        "binding_token": other_token,
                    }
                ),
                observed_provider_key_id="19",
            )
        self.assertEqual(
            await self.session.scalar(select(func.count()).select_from(NetworkIdentityORM)), 1
        )

    async def test_transient_down_binding_requires_explicit_verified_context(self) -> None:
        enrollment, token = await self.service.create_enrollment(
            node_id="node-a",
            provider="headscale",
            provider_key_id="down-key",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        payload = NetworkIdentityBind(
            provider="headscale",
            provider_node_id="down-provider-node",
            addresses=["100.64.0.31"],
            enrollment_id=enrollment.enrollment_id,
            binding_token=token,
        )
        node = await self.service.node_repo.get_by_node_id("node-a")
        assert node is not None
        node.status = NodeStatus.DOWN
        await self.session.flush()

        with self.assertRaises(NetworkAuthorizationError):
            await self.service.bind_identity(
                node_id="node-a",
                payload=payload,
                observed_provider_key_id="down-key",
            )

        bound = await self.service.bind_identity(
            node_id="node-a",
            payload=payload,
            observed_provider_key_id="down-key",
            allow_transient_down=True,
        )
        self.assertEqual(bound.provider_node_id, "down-provider-node")

    async def test_transient_down_context_never_allows_disabled_lifecycle_states(self) -> None:
        for index, status in enumerate(
            (NodeStatus.DRAFT, NodeStatus.DRAINING, NodeStatus.DISABLED),
            start=40,
        ):
            node = await self.service.node_repo.get_by_node_id("node-b")
            assert node is not None
            node.status = NodeStatus.HEALTHY
            await self.session.flush()
            enrollment, token = await self.service.create_enrollment(
                node_id="node-b",
                provider="headscale",
                provider_key_id=f"blocked-key-{index}",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
            )
            node.status = status
            await self.session.flush()
            with self.subTest(status=status.value), self.assertRaises(
                NetworkAuthorizationError
            ):
                await self.service.bind_identity(
                    node_id="node-b",
                    payload=NetworkIdentityBind(
                        provider="headscale",
                        provider_node_id=str(index),
                        addresses=[f"100.64.0.{index}"],
                        enrollment_id=enrollment.enrollment_id,
                        binding_token=token,
                    ),
                    observed_provider_key_id=f"blocked-key-{index}",
                    allow_transient_down=True,
                )

    async def test_link_route_relay_and_service_lifecycle(self) -> None:
        self.session.add_all(
            [
                NetworkIdentityORM(
                    identity_id="nid-route-a",
                    node_id="node-a",
                    provider="headscale",
                    provider_node_id="301",
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                ),
                NetworkIdentityORM(
                    identity_id="nid-route-b",
                    node_id="node-b",
                    provider="headscale",
                    provider_node_id="302",
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                ),
            ]
        )
        await self.session.flush()

        async def publish(_provider, _provider_node_id, prefix, enabled):
            return [prefix] if enabled else []

        self.service.route_publisher = publish
        link = await self.service.report_link(
            source_node_id="node-a",
            target_node_id="node-b",
            payload=NetworkLinkReport(
                path_type="relay",
                relay_region="fra",
                rtt_ms=81.5,
                jitter_ms=3.2,
                packet_loss_pct=0.1,
                mtu=1280,
            ),
        )
        self.assertEqual(link.path_type.value, "relay")
        updated = await self.service.report_link(
            source_node_id="node-a",
            target_node_id="node-b",
            payload=NetworkLinkReport(path_type="direct", rtt_ms=32),
        )
        self.assertEqual(updated.link_id, link.link_id)
        self.assertEqual(updated.path_type.value, "direct")

        first = await self.service.create_route(
            NetworkRouteCreate(
                prefix="10.20.0.0/24", site_id="site-a", advertiser_node_id="node-a"
            )
        )
        await self.service.approve_route(first.route_id, actor="operator")
        ha = await self.service.create_route(
            NetworkRouteCreate(
                prefix="10.20.0.0/24", site_id="site-a", advertiser_node_id="node-b"
            )
        )
        approved_ha = await self.service.approve_route(ha.route_id, actor="operator")
        self.assertEqual(approved_ha.state, RouteState.APPROVED)
        conflict = await self.service.create_route(
            NetworkRouteCreate(
                prefix="10.20.0.128/25", site_id="site-b", advertiser_node_id="node-b"
            )
        )
        with self.assertRaises(NetworkConflictError):
            await self.service.approve_route(conflict.route_id, actor="operator")

        relay = await self.service.upsert_relay(
            RelayRegionUpsert(
                relay_id="relay-fra-a",
                region_code="FRA",
                node_id="node-b",
                endpoint="https://relay.example.test",
                capacity_mbps=1000,
                current_throughput_mbps=250,
            )
        )
        self.assertEqual(relay.region_code, "fra")

        service = await self.service.create_service(
            NetworkServiceCreate(
                name="nas-admin",
                protocol="https",
                target_node_id="node-a",
                target_host="nas.internal.example",
                port_start=443,
                allowed_principals=["group:storage-operators"],
            )
        )
        self.assertEqual(service.port_end, 443)
        self.assertEqual(service.allowed_principals, ["group:storage-operators"])

    async def test_service_auto_endpoint_legacy_subject_resolution_fails_closed(self) -> None:
        enrollment, token = await self.service.create_enrollment(
            node_id="node-a",
            provider="headscale",
            provider_key_id="27",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        await self.service.bind_identity(
            node_id="node-a",
            payload=NetworkIdentityBind(
                provider="headscale",
                provider_node_id="201",
                dns_name="node-a.mesh.example",
                addresses=["100.64.0.20"],
                enrollment_id=enrollment.enrollment_id,
                binding_token=token,
            ),
            observed_provider_key_id="27",
        )
        requester_enrollment, requester_token = await self.service.create_enrollment(
            node_id="node-b",
            provider="headscale",
            provider_key_id="28",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
        await self.service.bind_identity(
            node_id="node-b",
            payload=NetworkIdentityBind(
                provider="headscale",
                provider_node_id="202",
                dns_name="node-b.mesh.example",
                addresses=["100.64.0.21"],
                enrollment_id=requester_enrollment.enrollment_id,
                binding_token=requester_token,
            ),
            observed_provider_key_id="28",
        )
        service = await self.service.create_service(
            NetworkServiceCreate(
                name="private-nas",
                protocol="https",
                target_node_id="node-a",
                port_start=443,
                allowed_principals=["node:node-b"],
                metadata={"internal_note": "must-not-be-in-resolved-response"},
            )
        )
        self.assertEqual(service.target_host, "node-a.mesh.example")
        with self.assertRaises(NetworkAuthorizationError):
            await self.service.resolve_services_for_node("node-b")
        await self.service.update_service(
            service.service_id,
            NetworkServiceUpdate(state="disabled"),
        )
        with self.assertRaises(NetworkAuthorizationError):
            await self.service.resolve_services_for_node("node-b")

    async def test_provider_link_resolution_requires_verified_active_bindings(self) -> None:
        for node_id, provider_node_id, key_id in (
            ("node-a", "101", "17"),
            ("node-b", "102", "18"),
        ):
            enrollment, token = await self.service.create_enrollment(
                node_id=node_id,
                provider="headscale",
                provider_key_id=key_id,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
            )
            await self.service.bind_identity(
                node_id=node_id,
                payload=NetworkIdentityBind(
                    provider="headscale",
                    provider_node_id=provider_node_id,
                    addresses=[f"100.64.0.{1 if node_id == 'node-a' else 2}"],
                    enrollment_id=enrollment.enrollment_id,
                    binding_token=token,
                ),
                observed_provider_key_id=key_id,
            )

        link = await self.service.report_provider_link(
            source_node_id="node-a",
            provider="headscale",
            provider_node_id="102",
            payload=NetworkLinkReport(path_type="direct", rtt_ms=12.5, mtu=1280),
        )
        self.assertEqual(link.target_node_id, "node-b")
        source_identity = (await self.service.list_identities(node_id="node-a"))[0]
        target_identity = (await self.service.list_identities(node_id="node-b"))[0]
        self.assertEqual(
            link.metadata["control_plane_evidence"],
            {
                "schema": "vpsaggregation.overlay-transport/v1",
                "provider": "headscale",
                "overlay_transport": "wireguard",
                "source_identity_id": source_identity.identity_id,
                "target_identity_id": target_identity.identity_id,
                "assurance": "identity_bound_node_report",
            },
        )
        self.assertEqual(link.metadata["transport_security"]["protocol"], "wireguard")
        self.assertFalse(
            link.metadata["transport_security"]["packet_capture_verified"]
        )
        with self.assertRaises(NetworkNotFoundError):
            await self.service.report_provider_link(
                source_node_id="node-a",
                provider="headscale",
                provider_node_id="999",
                payload=NetworkLinkReport(path_type="unknown"),
            )

    async def test_link_report_cannot_forge_control_plane_transport_evidence(self) -> None:
        for reserved_key in ("control_plane_evidence", "transport_security"):
            with self.assertRaises(ValueError):
                NetworkLinkReport(metadata={reserved_key: {"encrypted": True}})

        ordinary = await self.service.report_link(
            source_node_id="node-a",
            target_node_id="node-b",
            payload=NetworkLinkReport(metadata={"probe": "netcheck"}),
        )
        self.assertEqual(ordinary.metadata, {"probe": "netcheck"})

    async def test_policy_candidate_activation_and_rollback_are_audited(self) -> None:
        first = await self.service.create_policy_candidate(
            NetworkPolicyCreate(
                name="baseline",
                groups={"group:operators": ["alice@"]},
                tag_owners={"tag:controller": ["alice@"]},
                rules=[
                    NetworkPolicyRule(
                        subjects=["group:operators"],
                        destinations=["tag:controller"],
                        ports=["tcp:443", "icmp:*"],
                    )
                ],
            ),
            actor="alice",
        )
        self.assertEqual(first.compiled["grants"][0]["ip"], ["tcp:443", "icmp:*"])
        preview = await self.service.preview_policy(first.policy_id)
        self.assertEqual(preview.active_revision, None)
        self.assertTrue(any("tcp:443" in line for line in preview.unified_diff))
        active_first = await self.service.activate_policy(
            first.policy_id,
            actor="alice",
            expected_active_revision=None,
        )
        self.assertEqual(active_first.state.value, "active")

        second = await self.service.create_policy_candidate(
            NetworkPolicyCreate(
                name="baseline",
                tag_owners={
                    "tag:controller": ["alice@"],
                    "tag:storage": ["alice@"],
                },
                rules=[
                    NetworkPolicyRule(
                        subjects=["tag:controller"],
                        destinations=["tag:storage"],
                        ports=["tcp:18080"],
                    )
                ],
            ),
            actor="bob",
        )
        self.assertEqual(second.version, 2)
        with self.assertRaises(NetworkConflictError):
            await self.service.activate_policy(
                second.policy_id,
                actor="bob",
                expected_active_revision=None,
            )
        await self.service.activate_policy(
            second.policy_id,
            actor="bob",
            expected_active_revision=active_first.revision,
        )
        rolled_back = await self.service.rollback_policy(
            first.policy_id,
            actor="alice",
            expected_active_revision=second.revision,
        )
        self.assertEqual(rolled_back.state.value, "active")


class NetworkSchemaTests(unittest.TestCase):
    def test_policy_rejects_ambient_all_network_access(self) -> None:
        for rule in (
            {"subjects": ["*"], "destinations": ["tag:storage"], "ports": ["tcp:443"]},
            {"subjects": ["group:ops"], "destinations": ["*"], "ports": ["tcp:443"]},
            {"subjects": ["group:ops"], "destinations": ["tag:storage"], "ports": ["*"]},
        ):
            with self.subTest(rule=rule), self.assertRaises(ValidationError):
                NetworkPolicyRule(**rule)

    def test_policy_rejects_zero_and_ranges_covering_all_ports(self) -> None:
        for ports in (
            ["tcp:0"],
            ["tcp:1-65535"],
            ["udp:1-32767", "udp:32768-65535"],
            ["443"],
        ):
            with self.subTest(ports=ports), self.assertRaises(ValidationError):
                NetworkPolicyRule(
                    subjects=["group:ops"],
                    destinations=["tag:web"],
                    ports=ports,
                )

    def test_default_route_requires_explicit_exit_route(self) -> None:
        with self.assertRaises(ValidationError):
            NetworkRouteCreate(
                prefix="0.0.0.0/0",
                site_id="site-a",
                advertiser_node_id="node-a",
            )
