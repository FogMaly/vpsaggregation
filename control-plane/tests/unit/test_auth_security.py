from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.api.routes import files, nodes, remote_exec, strategies, transfers
from app.core.auth import (
    AdminPrincipal,
    AUTHENTICATION_ERROR,
    authenticate_api_key,
    authenticate_node_api_key,
    create_jwt_token,
    get_current_user,
    single_owner_session_authorized,
    verify_api_key,
)
from app.core.config import settings
from app.core.principal import (
    NodePrincipal,
    get_direct_node_principal,
    get_serial_managed_node_principal,
    require_node_access,
    resolve_node_principal,
)
from app.core.node_credentials import NodeCredentialManager
from app.models.file import ProviderInventoryCreate
from app.models.node import NodeInstallResult
from app.models.transfer import TransferReportCreate, TransferRequestCreate
from app.services.node_service import NodeService
from app.services.remote_exec_service import RemoteExecService


class FakeNodeRepository:
    def __init__(self, nodes_by_token=None, nodes_by_id=None):
        self.nodes_by_token = nodes_by_token or {}
        self.nodes_by_id = nodes_by_id or {}
        self.locked_token_hashes = []

    async def get_by_access_token_hash(self, access_token_hash: str):
        return self.nodes_by_token.get(access_token_hash)

    async def get_by_access_token_hash_for_update(self, access_token_hash: str):
        self.locked_token_hashes.append(access_token_hash)
        return self.nodes_by_token.get(access_token_hash)

    async def get_by_node_id(self, node_id: str):
        return self.nodes_by_id.get(node_id)


class SecuritySettingsMixin:
    def setUp(self):
        self.original_environment = settings.environment
        self.original_admin_keys = settings.api.api_keys
        self.original_node_keys = settings.api.node_api_keys
        self.original_legacy_registration = settings.api.legacy_node_registration_enabled
        self.original_privileged_mode = settings.privileged_access.mode
        self.original_owner_username = settings.privileged_access.owner_username
        self.original_remote_exec_enabled = settings.remote_exec.enabled
        settings.api.legacy_node_registration_enabled = False

    def tearDown(self):
        settings.environment = self.original_environment
        settings.api.api_keys = self.original_admin_keys
        settings.api.node_api_keys = self.original_node_keys
        settings.api.legacy_node_registration_enabled = self.original_legacy_registration
        settings.privileged_access.mode = self.original_privileged_mode
        settings.privileged_access.owner_username = self.original_owner_username
        settings.remote_exec.enabled = self.original_remote_exec_enabled


class AuthenticationTests(SecuritySettingsMixin, unittest.IsolatedAsyncioTestCase):
    def test_single_owner_mfa_browser_session_remains_action_ready(self):
        settings.privileged_access.mode = "single_owner"
        settings.privileged_access.owner_username = "owner"

        self.assertTrue(
            single_owner_session_authorized(
                username="owner",
                role="platform_admin",
                auth_method="password_totp",
                mfa=True,
            )
        )
        for rejected in (
            {"username": "other", "role": "platform_admin", "auth_method": "password_totp", "mfa": True},
            {"username": "owner", "role": "network_operator", "auth_method": "password_totp", "mfa": True},
            {"username": "owner", "role": "platform_admin", "auth_method": "api_key", "mfa": True},
            {"username": "owner", "role": "platform_admin", "auth_method": "password_totp", "mfa": False},
        ):
            self.assertFalse(single_owner_session_authorized(**rejected))

    def test_node_client_ip_ignores_untrusted_forwarding_headers(self):
        request = SimpleNamespace(
            headers={
                "x-forwarded-for": "203.0.113.90",
                "x-real-ip": "203.0.113.91",
            },
            client=SimpleNamespace(host="198.51.100.40"),
        )

        self.assertEqual(nodes._client_ip(request), "198.51.100.40")

    async def test_strategy_audit_actor_comes_from_authenticated_principal(self):
        strategy = SimpleNamespace(strategy_id="strategy-a")
        service = SimpleNamespace(
            activate_strategy=AsyncMock(return_value=strategy),
            rollback_active_strategy=AsyncMock(return_value=strategy),
        )
        iam = SimpleNamespace(consume_approval=AsyncMock(return_value=None))
        principal = AdminPrincipal(
            actor_id="admin_user:alice",
            auth_method="session",
            account_id=1,
            mfa=True,
            step_up=True,
        )

        await strategies.activate_transfer_strategy(
            "strategy-a",
            approval_id="approval-a",
            principal=principal,
            service=service,
            iam=iam,
        )
        await strategies.rollback_transfer_strategy(
            approval_id="approval-b",
            principal=principal,
            service=service,
            iam=iam,
        )

        service.activate_strategy.assert_awaited_once_with(
            "strategy-a",
            actor="admin_user:alice",
        )
        service.rollback_active_strategy.assert_awaited_once_with(
            actor="admin_user:alice"
        )

    async def test_protected_environments_fail_closed_without_keys(self):
        settings.api.api_keys = ""
        settings.api.node_api_keys = ""

        for environment in ("production", "staging", "unknown"):
            settings.environment = environment
            for dependency in (authenticate_api_key, authenticate_node_api_key):
                with self.assertRaises(HTTPException) as raised:
                    await dependency(None)
                self.assertEqual(raised.exception.status_code, 401)
                self.assertEqual(raised.exception.detail, AUTHENTICATION_ERROR)

    async def test_development_keeps_empty_key_compatibility(self):
        settings.environment = "development"
        settings.api.api_keys = ""
        settings.api.node_api_keys = ""

        self.assertTrue(await authenticate_api_key(None))
        self.assertTrue(await authenticate_node_api_key(None))

    async def test_legacy_registration_is_disabled_by_default_in_production(self):
        settings.environment = "production"
        settings.api.node_api_keys = "dedicated-enrollment-key"

        with self.assertRaises(HTTPException) as raised:
            await authenticate_node_api_key("dedicated-enrollment-key")
        self.assertEqual(raised.exception.status_code, 401)

    async def test_enabled_legacy_registration_is_still_forbidden_in_production(self):
        settings.environment = "production"
        settings.api.legacy_node_registration_enabled = True
        settings.api.api_keys = "admin-key,reused-key"
        settings.api.node_api_keys = (
            "dedicated-enrollment-key,node-a:scoped-node-key,reused-key"
        )

        for rejected in (
            "dedicated-enrollment-key",
            "admin-key",
            "scoped-node-key",
            "reused-key",
        ):
            with self.assertRaises(HTTPException) as raised:
                await authenticate_node_api_key(rejected)
            self.assertEqual(raised.exception.status_code, 401)

    async def test_local_independent_legacy_registration_accepts_only_unscoped_key(self):
        settings.environment = "test"
        settings.privileged_access.mode = "independent"
        settings.api.legacy_node_registration_enabled = True
        settings.api.api_keys = "admin-key,reused-key"
        settings.api.node_api_keys = (
            "dedicated-enrollment-key,node-a:scoped-node-key,reused-key"
        )

        self.assertTrue(await authenticate_node_api_key("dedicated-enrollment-key"))
        for rejected in ("admin-key", "scoped-node-key", "reused-key"):
            with self.assertRaises(HTTPException) as raised:
                await authenticate_node_api_key(rejected)
            self.assertEqual(raised.exception.status_code, 401)

    async def test_missing_and_wrong_keys_return_the_same_error(self):
        settings.environment = "production"
        settings.api.api_keys = "admin-key"

        details = []
        for supplied in (None, "wrong-key"):
            with self.assertRaises(HTTPException) as raised:
                await authenticate_api_key(supplied)
            details.append((raised.exception.status_code, raised.exception.detail))
        self.assertEqual(details[0], details[1])

    async def test_api_key_comparison_checks_every_candidate(self):
        with patch("app.core.auth.secrets.compare_digest", side_effect=lambda left, right: left == right) as compare:
            self.assertTrue(verify_api_key("match", {"first", "match", "last"}))
        self.assertEqual(compare.call_count, 3)

    async def test_malformed_jwt_does_not_expose_decoder_details(self):
        with self.assertRaises(HTTPException) as raised:
            await get_current_user("not-a-jwt")
        self.assertEqual(raised.exception.status_code, 401)
        self.assertEqual(raised.exception.detail, AUTHENTICATION_ERROR)

    async def test_unpersisted_admin_session_bearer_is_rejected(self):
        settings.environment = "production"
        settings.api.api_keys = "admin-key"
        token = create_jwt_token("admin", scope="admin_session")
        with self.assertRaises(HTTPException):
            await authenticate_api_key(None, f"Bearer {token}")

        generic_token = create_jwt_token("admin")
        with self.assertRaises(HTTPException):
            await authenticate_api_key(None, f"Bearer {generic_token}")

    async def test_unpersisted_admin_session_cannot_create_a_draft_node(self):
        settings.environment = "production"
        settings.api.legacy_node_registration_enabled = True
        settings.api.api_keys = "admin-key"
        settings.api.node_api_keys = "enrollment-key"
        token = create_jwt_token("admin", scope="admin_session")

        with self.assertRaises(HTTPException):
            await authenticate_node_api_key(None, f"Bearer {token}")

        generic_token = create_jwt_token("admin")
        with self.assertRaises(HTTPException):
            await authenticate_node_api_key(None, f"Bearer {generic_token}")

        with self.assertRaises(HTTPException):
            await authenticate_node_api_key(
                "enrollment-key",
                f"Bearer {token}",
            )


class PrincipalTests(SecuritySettingsMixin, unittest.IsolatedAsyncioTestCase):
    async def test_direct_node_authentication_holds_the_credential_row_lock(self):
        settings.environment = "production"
        manager = NodeCredentialManager("n" * 48)
        material = manager.next_material("node-locked")
        node = SimpleNamespace(
            node_id="node-locked",
            status="enabled",
            access_token_hash=material.token_hash,
            access_token_version=material.version,
            access_token_revoked_at=None,
        )
        repository = FakeNodeRepository({material.token_hash: node})

        with (
            patch("app.core.principal.NodeCredentialManager", return_value=manager),
            patch("app.core.principal.NodeRepository", return_value=repository),
        ):
            principal = await get_direct_node_principal(
                node_token=material.token,
                db=object(),
            )

        self.assertEqual(principal.node_id, "node-locked")
        self.assertEqual(repository.locked_token_hashes, [material.token_hash])

    async def test_serial_managed_authentication_takes_gate_before_node_row(self):
        settings.environment = "production"
        manager = NodeCredentialManager("n" * 48)
        material = manager.next_material("node-serial")
        order: list[str] = []
        node = SimpleNamespace(
            node_id="node-serial",
            status="enabled",
            access_token_hash=material.token_hash,
            access_token_version=material.version,
            access_token_revoked_at=None,
        )

        class OrderedNodeRepository(FakeNodeRepository):
            async def get_by_access_token_hash(self, access_token_hash: str):
                order.append("read")
                return await super().get_by_access_token_hash(access_token_hash)

            async def get_by_access_token_hash_for_update(self, access_token_hash: str):
                order.append("node")
                return await super().get_by_access_token_hash_for_update(
                    access_token_hash
                )

        class OrderedEnrollmentRepository:
            def __init__(self, _session):
                pass

            async def lock_managed_onboarding_gate(self) -> None:
                order.append("gate")

        repository = OrderedNodeRepository({material.token_hash: node})
        with (
            patch("app.core.principal.NodeCredentialManager", return_value=manager),
            patch("app.core.principal.NodeRepository", return_value=repository),
            patch(
                "app.repositories.device_enrollment_repo.DeviceEnrollmentRepository",
                OrderedEnrollmentRepository,
            ),
        ):
            principal = await get_serial_managed_node_principal(
                node_token=material.token,
                db=object(),
            )

        self.assertEqual(principal.node_id, "node-serial")
        self.assertEqual(order, ["read", "gate", "node"])

    async def test_invalid_serial_managed_credentials_never_take_global_gate(self):
        settings.environment = "production"
        manager = NodeCredentialManager("n" * 48)
        gate = AsyncMock()

        class EnrollmentRepository:
            def __init__(self, _session):
                self.lock_managed_onboarding_gate = gate

        with (
            patch("app.core.principal.NodeCredentialManager", return_value=manager),
            patch(
                "app.core.principal.NodeRepository",
                return_value=FakeNodeRepository(),
            ),
            patch(
                "app.repositories.device_enrollment_repo.DeviceEnrollmentRepository",
                EnrollmentRepository,
            ),
        ):
            for token in (None, manager.derive("absent-node", 1).token):
                with self.subTest(token_present=token is not None):
                    with self.assertRaises(HTTPException) as raised:
                        await get_serial_managed_node_principal(
                            node_token=token,
                            db=object(),
                        )
                    self.assertEqual(raised.exception.status_code, 401)

        gate.assert_not_awaited()

    async def test_serial_managed_authentication_rechecks_after_gate(self):
        settings.environment = "production"
        manager = NodeCredentialManager("n" * 48)
        material = manager.derive("rotated-node", 1)
        candidate = SimpleNamespace(
            node_id="rotated-node",
            status="enabled",
            access_token_hash=material.token_hash,
            access_token_version=1,
            access_token_revoked_at=None,
        )
        gate = AsyncMock()

        class RotatedRepository(FakeNodeRepository):
            async def get_by_access_token_hash_for_update(self, access_token_hash: str):
                self.locked_token_hashes.append(access_token_hash)
                return None

        class EnrollmentRepository:
            def __init__(self, _session):
                self.lock_managed_onboarding_gate = gate

        repository = RotatedRepository({material.token_hash: candidate})
        with (
            patch("app.core.principal.NodeCredentialManager", return_value=manager),
            patch("app.core.principal.NodeRepository", return_value=repository),
            patch(
                "app.repositories.device_enrollment_repo.DeviceEnrollmentRepository",
                EnrollmentRepository,
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                await get_serial_managed_node_principal(
                    node_token=material.token,
                    db=object(),
                )

        self.assertEqual(raised.exception.status_code, 401)
        gate.assert_awaited_once_with()
        self.assertEqual(repository.locked_token_hashes, [material.token_hash])

    async def test_node_token_is_bound_to_one_node(self):
        settings.environment = "production"
        manager = NodeCredentialManager("n" * 48)
        material = manager.next_material("node-a")
        node = SimpleNamespace(
            node_id="node-a",
            access_token_hash=material.token_hash,
            access_token_version=material.version,
            access_token_revoked_at=None,
        )
        principal = await resolve_node_principal(
            node_token=material.token,
            api_key=None,
            node_repo=FakeNodeRepository({material.token_hash: node}),
            credential_manager=manager,
        )

        require_node_access(principal, "node-a")
        with self.assertRaises(HTTPException) as raised:
            require_node_access(principal, "node-b")
        self.assertEqual(raised.exception.status_code, 403)

    async def test_scoped_legacy_key_cannot_cross_nodes(self):
        settings.environment = "production"
        settings.api.node_api_keys = "node-a:legacy-a,node-b:legacy-b,global-enrollment"

        principal = await resolve_node_principal(
            node_token=None,
            api_key="legacy-a",
            node_repo=FakeNodeRepository(
                nodes_by_id={"node-a": SimpleNamespace(node_id="node-a", status="enabled")}
            ),
        )
        self.assertEqual(principal.node_id, "node-a")
        require_node_access(principal, "node-a")
        with self.assertRaises(HTTPException):
            require_node_access(principal, "node-b")

        unscoped = await resolve_node_principal(
            node_token=None,
            api_key="global-enrollment",
            node_repo=FakeNodeRepository(),
        )
        with self.assertRaises(HTTPException):
            require_node_access(unscoped, "node-a")

    async def test_unpersisted_admin_bearer_cannot_access_node_owned_admin_views(self):
        settings.environment = "production"
        settings.api.api_keys = "admin-key"
        token = create_jwt_token("admin", scope="admin_session")
        with self.assertRaises(HTTPException):
            await resolve_node_principal(
                node_token=None,
                api_key=None,
                authorization=f"Bearer {token}",
                node_repo=FakeNodeRepository(),
            )

    async def test_configured_development_keys_do_not_allow_anonymous_access(self):
        settings.environment = "development"
        settings.api.node_api_keys = "configured-key"

        with self.assertRaises(HTTPException):
            await resolve_node_principal(
                node_token=None,
                api_key=None,
                node_repo=FakeNodeRepository(),
            )


class NodeRouteOwnershipTests(SecuritySettingsMixin, unittest.IsolatedAsyncioTestCase):
    async def test_node_can_resolve_its_identity_from_token_principal(self):
        result = await nodes.get_current_node_identity(principal=NodePrincipal(node_id="node-a"))
        self.assertEqual(result, {"node_id": "node-a"})

    async def test_admin_principal_cannot_masquerade_as_current_node(self):
        with self.assertRaises(HTTPException) as raised:
            await nodes.get_current_node_identity(principal=NodePrincipal(node_id=None, is_admin=True))
        self.assertEqual(raised.exception.status_code, 403)

    async def test_path_heartbeat_rejects_another_node_id(self):
        with self.assertRaises(HTTPException) as raised:
            await nodes.process_heartbeat(
                request=SimpleNamespace(headers={}, client=None),
                node_id="node-b",
                heartbeat=SimpleNamespace(),
                principal=NodePrincipal(node_id="node-a"),
                service=SimpleNamespace(),
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_install_result_is_recorded_for_token_node_only(self):
        expected = SimpleNamespace(node_id="node-a", last_install_status="success")
        service = SimpleNamespace(record_install_result=AsyncMock(return_value=expected))
        payload = NodeInstallResult(status="success", scheduler="systemd", message="started")

        result = await nodes.record_install_result(
            result=payload,
            principal=NodePrincipal(node_id="node-a"),
            service=service,
        )

        self.assertIs(result, expected)
        service.record_install_result.assert_awaited_once_with("node-a", payload)

    async def test_install_result_rejects_unscoped_principal(self):
        with self.assertRaises(HTTPException) as raised:
            await nodes.record_install_result(
                result=NodeInstallResult(status="failed", message="boom"),
                principal=NodePrincipal(node_id=None, is_admin=True),
                service=SimpleNamespace(),
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_asset_audit_alias_can_claim_for_canonical_node(self):
        service = SimpleNamespace(claim_next=AsyncMock(return_value={"task_id": "rex"}))
        with patch("app.api.routes.remote_exec._alias_target", return_value="node-a"):
            result = await remote_exec.claim_remote_exec_task(
                node_id="agent-alias",
                principal=NodePrincipal(node_id="node-a"),
                service=service,
            )
        self.assertEqual(result, {"task_id": "rex"})
        service.claim_next.assert_awaited_once_with("node-a")

    async def test_alias_principal_can_finish_canonical_task(self):
        task = SimpleNamespace(node_id="node-a")
        updated = SimpleNamespace(task_id="rex", node_id="node-a", status="finished")
        service = SimpleNamespace(
            get_task=AsyncMock(return_value=task),
            finish_task=AsyncMock(return_value=updated),
        )
        with patch("app.api.routes.remote_exec._alias_target", side_effect=lambda value: "node-a" if value == "agent-alias" else None):
            result = await remote_exec.finish_remote_exec_task(
                task_id="rex",
                result=remote_exec.RemoteExecResult(exit_code=0),
                principal=NodePrincipal(node_id="agent-alias"),
                service=service,
            )
        self.assertIs(result, updated)
        service.finish_task.assert_awaited_once()

    async def test_database_komari_alias_can_claim_canonical_task(self):
        service = SimpleNamespace(
            resolve_node_alias=AsyncMock(return_value="legacy-ui-synology"),
            claim_next=AsyncMock(return_value={"task_id": "rex-synology"}),
        )
        with patch("app.api.routes.remote_exec._alias_target", return_value=None):
            result = await remote_exec.claim_remote_exec_task(
                node_id="komari-f0e2da14",
                principal=NodePrincipal(node_id="legacy-ui-synology"),
                service=service,
            )
        self.assertEqual(result, {"task_id": "rex-synology"})
        service.claim_next.assert_awaited_once_with("legacy-ui-synology")

    async def test_unknown_asset_audit_alias_is_rejected(self):
        with patch("app.api.routes.remote_exec._alias_target", return_value=None):
            with self.assertRaises(HTTPException):
                await remote_exec.claim_remote_exec_task(
                    node_id="agent-alias",
                    principal=NodePrincipal(node_id="node-a"),
                    service=SimpleNamespace(claim_next=AsyncMock()),
                )

    async def test_transfer_request_rejects_another_consumer_id(self):
        payload = TransferRequestCreate(
            consumer_id="node-b",
            content_hash="sha256:0123456789abcdef",
        )
        with self.assertRaises(HTTPException) as raised:
            await transfers.create_request(
                payload=payload,
                auto_plan=True,
                principal=NodePrincipal(node_id="node-a"),
                service=SimpleNamespace(),
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_provider_inventory_rejects_another_provider_id(self):
        payload = ProviderInventoryCreate(content_hash="sha256:0123456789abcdef")
        with self.assertRaises(HTTPException) as raised:
            await files.declare_inventory(
                provider_id="node-b",
                payload=payload,
                plan_pending=False,
                principal=NodePrincipal(node_id="node-a"),
                service=SimpleNamespace(),
                transfer_service=SimpleNamespace(),
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_admin_cannot_impersonate_provider_inventory(self):
        payload = ProviderInventoryCreate(content_hash="sha256:0123456789abcdef")
        with self.assertRaises(HTTPException) as raised:
            await files.declare_inventory(
                provider_id="node-a",
                payload=payload,
                plan_pending=False,
                principal=NodePrincipal(node_id=None, is_admin=True),
                service=SimpleNamespace(),
                transfer_service=SimpleNamespace(),
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_report_participant_must_match_principal_and_plan_consumer(self):
        class TransferServiceStub:
            async def get_plan(self, plan_id):
                return SimpleNamespace(consumer_id="node-b")

        payload = TransferReportCreate(
            plan_id="plan-a",
            participant_id="node-a",
            success=True,
        )
        with self.assertRaises(HTTPException) as raised:
            await transfers.create_report(
                plan_id="plan-a",
                payload=payload,
                principal=NodePrincipal(node_id="node-a"),
                service=TransferServiceStub(),
            )
        self.assertEqual(raised.exception.status_code, 403)


class RemoteExecTests(SecuritySettingsMixin, unittest.IsolatedAsyncioTestCase):
    def test_new_node_tokens_are_versioned_and_hashable(self):
        manager = NodeCredentialManager("n" * 48)
        material = manager.next_material("node-a")
        self.assertTrue(material.token.startswith("vpsn.v1."))
        self.assertEqual(len(material.token_hash), 64)
        self.assertNotIn(material.token, material.token_hash)

    async def test_remote_exec_is_disabled_by_default(self):
        settings.remote_exec.enabled = False
        with self.assertRaises(HTTPException) as raised:
            await remote_exec.require_remote_exec_enabled()
        self.assertEqual(raised.exception.status_code, 404)

        with self.assertRaises(RuntimeError):
            await RemoteExecService(None, None).claim_next("node-a")

    async def test_remote_exec_requires_explicit_enablement(self):
        settings.remote_exec.enabled = True
        self.assertIsNone(await remote_exec.require_remote_exec_enabled())


if __name__ == "__main__":
    unittest.main()
