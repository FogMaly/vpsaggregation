"""Security and response-boundary tests for the external Agent API."""
from __future__ import annotations

import json
import hashlib
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import Depends, FastAPI
from pydantic import SecretStr, ValidationError

from app.api.routes.agent_api import (
    get_agent_decision_repository,
    get_agent_health_service,
    get_agent_ingress_repository,
    get_agent_node_repository,
    get_agent_overlay_service,
    get_agent_resource_pool_repository,
    get_agent_transfer_service,
    router,
)
from app.core.agent_api_config import AgentAPISettings, agent_api_settings
from app.core.agent_auth import (
    AgentCredentialConfigurationError,
    authenticate_agent_api_key,
    enforce_agent_intent_rate_limit,
    parse_agent_credentials,
)
from app.core.auth import authenticate_api_key
from app.core.config import settings
from app.models.transfer import (
    DownloadPlanResponse,
    TransferOverviewMetrics,
    TransferOverviewResponse,
    TransferReportResponse,
    TransferRequestResponse,
)
from app.services.overlay_service import OverlayHealth, OverlayNode


AGENT_KEY = "agent-read-key"
SECRET_VALUES = (
    "node-access-secret",
    "transfer-auth-secret",
    "request-constraint-secret",
    "report-metadata-secret",
)


class AgentAPISettingsTests(unittest.TestCase):
    def test_intent_routes_apply_the_separate_hourly_limiter(self) -> None:
        for path in ("/api/agent/v1/intents", "/api/agent/v1/diagnoses"):
            route = next(item for item in router.routes if item.path == path)
            dependencies = {item.call for item in route.dependant.dependencies}
            self.assertIn(enforce_agent_intent_rate_limit, dependencies)

    def test_api_is_disabled_and_unconfigured_by_default(self) -> None:
        config = AgentAPISettings(_env_file=None)

        self.assertFalse(config.enabled)
        self.assertEqual(config.clients.get_secret_value(), "")
        self.assertEqual(config.keys.get_secret_value(), "")
        self.assertEqual(config.key_header, "X-Agent-API-Key")

    def test_header_name_rejects_whitespace_and_colons(self) -> None:
        for value in ("X Agent Key", "X-Agent-Key:", ""):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                AgentAPISettings(_env_file=None, key_header=value)

    def test_documented_environment_names_load_dedicated_keys(self) -> None:
        with patch.dict(
            os.environ,
            {
                "CP_AGENT_API_ENABLED": "true",
                "CP_AGENT_API_KEYS": "first-agent-key,second-agent-key",
            },
            clear=False,
        ):
            config = AgentAPISettings(_env_file=None)

        self.assertTrue(config.enabled)
        self.assertEqual(
            config.keys.get_secret_value(),
            "first-agent-key,second-agent-key",
        )

    def test_credential_registry_rejects_duplicate_key_digests(self) -> None:
        digest = hashlib.sha256(b"same-key").hexdigest()
        entry = {
            "agent_id": "operations-agent",
            "owner": "platform-team",
            "audience": "vpsaggregation-agent-v1",
            "scopes": ["health:read"],
            "key_sha256": digest,
            "status": "active",
        }
        with self.assertRaises(AgentCredentialConfigurationError):
            parse_agent_credentials(
                SecretStr(
                    json.dumps(
                        [
                            {**entry, "credential_id": "key-a"},
                            {**entry, "credential_id": "key-b"},
                        ]
                    )
                )
            )


class AgentAPITestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_enabled = agent_api_settings.enabled
        self.original_keys = agent_api_settings.keys
        self.original_clients = agent_api_settings.clients
        self.original_requests_per_minute = agent_api_settings.requests_per_minute
        self.original_environment = settings.environment
        self.original_admin_keys = settings.api.api_keys
        agent_api_settings.enabled = True
        agent_api_settings.clients = SecretStr("")
        agent_api_settings.keys = SecretStr(AGENT_KEY)
        agent_api_settings.requests_per_minute = 10_000
        settings.environment = "production"
        settings.api.api_keys = "admin-only-key"
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://control.test",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        self.app.dependency_overrides.clear()
        agent_api_settings.enabled = self.original_enabled
        agent_api_settings.clients = self.original_clients
        agent_api_settings.keys = self.original_keys
        agent_api_settings.requests_per_minute = self.original_requests_per_minute
        settings.environment = self.original_environment
        settings.api.api_keys = self.original_admin_keys

    @staticmethod
    def auth_headers() -> dict[str, str]:
        return {"X-Agent-API-Key": AGENT_KEY}


class AgentAPIAuthenticationTests(AgentAPITestCase):
    @staticmethod
    def credential(
        key: str,
        *,
        credential_id: str,
        agent_id: str = "operations-agent",
        scopes: list[str] | None = None,
        status: str = "active",
        expires_at: str | None = None,
    ) -> dict:
        return {
            "credential_id": credential_id,
            "agent_id": agent_id,
            "owner": "platform-team",
            "audience": "vpsaggregation-agent-v1",
            "scopes": scopes or ["health:read"],
            "key_sha256": hashlib.sha256(key.encode()).hexdigest(),
            "status": status,
            **({"expires_at": expires_at} if expires_at else {}),
        }

    async def test_agent_key_is_independent_and_responses_are_not_cacheable(self) -> None:
        anonymous = await self.client.get("/api/agent/v1/health")
        admin_header = await self.client.get(
            "/api/agent/v1/health",
            headers={"X-API-Key": AGENT_KEY},
        )
        invalid = await self.client.get(
            "/api/agent/v1/health",
            headers={"X-Agent-API-Key": "wrong"},
        )
        valid = await self.client.get(
            "/api/agent/v1/health",
            headers=self.auth_headers(),
        )

        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(admin_header.status_code, 401)
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.json(), {"status": "healthy"})
        self.assertEqual(valid.headers["Cache-Control"], "private, no-store")
        self.assertEqual(valid.headers["Pragma"], "no-cache")
        self.assertEqual(invalid.headers["Cache-Control"], "no-store")

    async def test_disabled_api_rejects_an_otherwise_valid_key(self) -> None:
        agent_api_settings.enabled = False

        response = await self.client.get(
            "/api/agent/v1/health",
            headers=self.auth_headers(),
        )

        self.assertEqual(response.status_code, 401)

    async def test_stable_identity_survives_credential_rotation(self) -> None:
        first_key = "first-rotation-key-with-enough-entropy"
        second_key = "second-rotation-key-with-enough-entropy"
        agent_api_settings.keys = SecretStr("")
        agent_api_settings.clients = SecretStr(
            json.dumps(
                [
                    self.credential(first_key, credential_id="ops-2026-07-a"),
                    self.credential(second_key, credential_id="ops-2026-07-b"),
                ]
            )
        )

        @self.app.get("/agent-identity")
        async def agent_identity(principal=Depends(authenticate_agent_api_key)):
            return {
                "agent_id": principal.agent_id,
                "credential_id": principal.credential_id,
                "owner": principal.owner,
            }

        first = await self.client.get(
            "/agent-identity", headers={"X-Agent-API-Key": first_key}
        )
        second = await self.client.get(
            "/agent-identity", headers={"X-Agent-API-Key": second_key}
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["agent_id"], second.json()["agent_id"])
        self.assertNotEqual(first.json()["credential_id"], second.json()["credential_id"])

    async def test_scope_expiry_and_revocation_are_enforced(self) -> None:
        health_key = "health-only-key-with-enough-entropy"
        expired_key = "expired-agent-key-with-enough-entropy"
        revoked_key = "revoked-agent-key-with-enough-entropy"
        agent_api_settings.keys = SecretStr("")
        agent_api_settings.clients = SecretStr(
            json.dumps(
                [
                    self.credential(health_key, credential_id="health-reader"),
                    self.credential(
                        expired_key,
                        credential_id="expired-reader",
                        expires_at="2020-01-01T00:00:00Z",
                    ),
                    self.credential(
                        revoked_key,
                        credential_id="revoked-reader",
                        status="revoked",
                    ),
                ]
            )
        )

        health = await self.client.get(
            "/api/agent/v1/health", headers={"X-Agent-API-Key": health_key}
        )
        forbidden = await self.client.get(
            "/api/agent/v1/nodes", headers={"X-Agent-API-Key": health_key}
        )
        expired = await self.client.get(
            "/api/agent/v1/health", headers={"X-Agent-API-Key": expired_key}
        )
        revoked = await self.client.get(
            "/api/agent/v1/health", headers={"X-Agent-API-Key": revoked_key}
        )
        self.assertEqual(health.status_code, 200)
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(revoked.status_code, 401)

    async def test_agent_credential_cannot_authorize_an_admin_route(self) -> None:
        @self.app.get("/admin-test", dependencies=[Depends(authenticate_api_key)])
        async def admin_test():
            return {"status": "admin"}

        agent_key_as_admin_key = await self.client.get(
            "/admin-test",
            headers={"X-API-Key": AGENT_KEY},
        )
        agent_header = await self.client.get(
            "/admin-test",
            headers=self.auth_headers(),
        )
        actual_admin = await self.client.get(
            "/admin-test",
            headers={"X-API-Key": "admin-only-key"},
        )

        self.assertEqual(agent_key_as_admin_key.status_code, 401)
        self.assertEqual(agent_header.status_code, 401)
        self.assertEqual(actual_admin.status_code, 200)

    async def test_router_only_allows_get_and_scoped_intent_submission(self) -> None:
        allowed_posts = {"/api/agent/v1/intents", "/api/agent/v1/diagnoses"}
        for route in router.routes:
            with self.subTest(path=route.path):
                expected = {"POST"} if route.path in allowed_posts else {"GET"}
                self.assertEqual(route.methods, expected)

        response = await self.client.post(
            "/api/agent/v1/health",
            headers=self.auth_headers(),
        )
        self.assertEqual(response.status_code, 405)


class AgentAPIReadinessTests(AgentAPITestCase):
    async def test_readiness_preserves_status_but_drops_worker_details(self) -> None:
        class FailedHealthService:
            async def readiness(self):
                return False, {
                    "status": "not_ready",
                    "checks": {
                        "database": {
                            "status": "down",
                            "required": True,
                            "error": "postgresql://user:password@db.invalid/control",
                            "latency_ms": 4.25,
                        }
                    },
                    "workers": {"internal_secret": "do-not-return"},
                }

        self.app.dependency_overrides[get_agent_health_service] = FailedHealthService
        response = await self.client.get(
            "/api/agent/v1/ready",
            headers=self.auth_headers(),
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "not_ready")
        self.assertEqual(response.json()["checks"]["database"]["error"], "probe_failed")
        self.assertNotIn("workers", response.json())
        self.assertNotIn("internal_secret", response.text)


class AgentAPIRedactionTests(AgentAPITestCase):
    async def test_nodes_use_repository_reads_and_exclude_node_secrets(self) -> None:
        now = datetime(2026, 7, 19, 3, 0, 0)
        node = SimpleNamespace(
            node_id="node-a",
            name="Node A",
            region="EU",
            status="healthy",
            role="worker",
            priority=5,
            remote_exec_enabled=False,
            auto_update_enabled=True,
            desired_agent_version="1.2.3",
            agent_version="1.2.2",
            last_heartbeat_at=now,
            rtt_ms=10.0,
            packet_loss_pct=0.0,
            cpu_usage_pct=20.0,
            memory_usage_pct=30.0,
            free_bandwidth_mbps=100.0,
            disk_used_pct=40.0,
            load1=0.5,
            created_at=now,
            updated_at=now,
            access_token=SECRET_VALUES[0],
            last_install_message=f"installer --token {SECRET_VALUES[0]}",
        )

        class NodeRepositoryStub:
            def __init__(self) -> None:
                self.list_calls = []

            async def list(self, **kwargs):
                self.list_calls.append(kwargs)
                return [node]

            async def get_by_node_id(self, node_id: str):
                return node if node_id == "node-a" else None

        repository = NodeRepositoryStub()
        self.app.dependency_overrides[get_agent_node_repository] = lambda: repository

        listed = await self.client.get(
            "/api/agent/v1/nodes?status=healthy&region=EU&limit=10",
            headers=self.auth_headers(),
        )
        fetched = await self.client.get(
            "/api/agent/v1/nodes/node-a",
            headers=self.auth_headers(),
        )

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(listed.json()[0]["node_id"], "node-a")
        self.assertEqual(repository.list_calls[0]["filters"]["region"], "EU")
        self.assertNotIn("access_token", listed.json()[0])
        self.assertNotIn("last_install_message", listed.json()[0])
        self.assertNotIn(SECRET_VALUES[0], listed.text + fetched.text)

    async def test_transfer_overview_drops_tokens_constraints_and_metadata(self) -> None:
        now = datetime(2026, 7, 19, 3, 0, 0)
        overview = TransferOverviewResponse(
            metrics=TransferOverviewMetrics(request_count=1, plan_count=1, report_count=1),
            recent_requests=[
                TransferRequestResponse(
                    id=1,
                    request_id="req-a",
                    consumer_id="node-a",
                    content_hash="sha256:abcdef0123456789",
                    constraints_json=json.dumps({"credential": SECRET_VALUES[2]}),
                    idempotency_key="private-idempotency-key",
                    created_at=now,
                    updated_at=now,
                )
            ],
            recent_plans=[
                DownloadPlanResponse(
                    id=1,
                    plan_id="plan-a",
                    request_id="req-a",
                    consumer_id="node-a",
                    content_hash="sha256:abcdef0123456789",
                    selected_providers_json=json.dumps(
                        [{"endpoint": "https://provider.test/private"}]
                    ),
                    auth_tokens_json=json.dumps({"token": SECRET_VALUES[1]}),
                    created_at=now,
                    updated_at=now,
                )
            ],
            recent_reports=[
                TransferReportResponse(
                    id=1,
                    report_id="report-a",
                    plan_id="plan-a",
                    participant_id="node-a",
                    metadata_json=json.dumps({"secret": SECRET_VALUES[3]}),
                    created_at=now,
                )
            ],
        )

        class TransferServiceStub:
            async def get_overview(self, limit: int):
                self.limit = limit
                return overview

        service = TransferServiceStub()
        self.app.dependency_overrides[get_agent_transfer_service] = lambda: service
        response = await self.client.get(
            "/api/agent/v1/transfers/overview?limit=7",
            headers=self.auth_headers(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(service.limit, 7)
        body = response.json()
        self.assertNotIn("constraints_json", body["recent_requests"][0])
        self.assertNotIn("idempotency_key", body["recent_requests"][0])
        self.assertNotIn("selected_providers_json", body["recent_plans"][0])
        self.assertNotIn("auth_tokens_json", body["recent_plans"][0])
        self.assertNotIn("metadata_json", body["recent_reports"][0])
        for secret in SECRET_VALUES:
            self.assertNotIn(secret, response.text)

    async def test_other_inventory_surfaces_apply_minimal_response_contracts(self) -> None:
        now = datetime(2026, 7, 19, 3, 0, 0)

        class PoolRepositoryStub:
            async def list_pools(self, **kwargs):
                self.filters = kwargs
                return [
                    SimpleNamespace(
                        pool_id="pool-a",
                        name="Relay Pool",
                        pool_type="relay",
                        description="regional relays",
                        enabled=True,
                        scheduling_weight=100,
                        metadata_json='{"credential":"pool-metadata-secret"}',
                        created_at=now,
                        updated_at=now,
                    )
                ]

        class IngressRepositoryStub:
            async def list_published(self):
                return [
                    SimpleNamespace(
                        ingress_id="ing-a",
                        path="service.internal",
                        target_node_id="node-a",
                        status="published",
                        priority=10,
                        ttl_seconds=120,
                        metadata_json='{"credential":"ingress-metadata-secret"}',
                        created_at=now,
                        updated_at=now,
                        expires_at=now,
                    )
                ]

        class DecisionRepositoryStub:
            async def list_by_type(self, decision_type, *, limit: int):
                self.query = (decision_type, limit)
                return [
                    SimpleNamespace(
                        decision_id="dec-a",
                        decision_type="path_selection",
                        ingress_path="service.internal",
                        selected_node_id="node-a",
                        previous_node_id="node-b",
                        score=0.9,
                        reason="lowest healthy latency",
                        created_by="admin-identity-secret",
                        expires_at=now,
                        created_at=now,
                    )
                ]

        class OverlayServiceStub:
            async def health(self):
                return OverlayHealth(provider="headscale", status="healthy")

            async def list_nodes(self):
                return [
                    OverlayNode(
                        id="7",
                        name="relay-a",
                        given_name="relay-a",
                        user_id="headscale-user-id-secret",
                        user="headscale-user-secret",
                        ip_addresses=["100.64.0.7"],
                        online=True,
                        last_seen="2026-07-19T03:00:00Z",
                        expiry=None,
                        created_at="2026-07-01T00:00:00Z",
                        tags=["tag:relay"],
                    )
                ]

        pool_repository = PoolRepositoryStub()
        decision_repository = DecisionRepositoryStub()
        self.app.dependency_overrides[get_agent_resource_pool_repository] = lambda: pool_repository
        self.app.dependency_overrides[get_agent_ingress_repository] = IngressRepositoryStub
        self.app.dependency_overrides[get_agent_decision_repository] = lambda: decision_repository
        self.app.dependency_overrides[get_agent_overlay_service] = OverlayServiceStub

        paths = (
            "/api/agent/v1/resource-pools?pool_type=relay&enabled=true&limit=5",
            "/api/agent/v1/ingress",
            "/api/agent/v1/decisions?decision_type=path_selection&limit=3",
            "/api/agent/v1/overlay/health",
            "/api/agent/v1/overlay/nodes",
        )
        responses = [
            await self.client.get(path, headers=self.auth_headers()) for path in paths
        ]

        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertEqual(pool_repository.filters["pool_type"], "relay")
        self.assertEqual(decision_repository.query[1], 3)
        serialized = "".join(response.text for response in responses)
        for secret in (
            "pool-metadata-secret",
            "ingress-metadata-secret",
            "admin-identity-secret",
            "headscale-user-id-secret",
            "headscale-user-secret",
        ):
            self.assertNotIn(secret, serialized)
        self.assertNotIn("metadata_json", serialized)
        self.assertNotIn("created_by", serialized)
        self.assertNotIn('"user"', responses[-1].text)
        self.assertNotIn('"user_id"', responses[-1].text)


if __name__ == "__main__":
    unittest.main()
