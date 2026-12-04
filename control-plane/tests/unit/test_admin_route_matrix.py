"""Executable authorization matrix for every control-plane mutation route."""
from __future__ import annotations

import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.api import create_app
from app.api.routes.overlay import (
    get_overlay_iam_service,
    get_overlay_service,
    router as overlay_router,
)
from app.core.auth import AdminPrincipal, get_authenticated_admin_principal
from app.core.config import settings
from app.core.rbac import ALL_ADMIN_PERMISSIONS, permissions_for_role
from app.services.iam_service import IAMAuthorizationError


MUTATION_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# These are authenticated bootstrap, workload, or node-owned mutation APIs.
# Every other mutation must declare an administrator permission dependency.
NON_ADMIN_MUTATIONS = frozenset(
    {
        "bootstrap_device_enrollment",
        "acknowledge_device_enrollment_bootstrap",
        "claim_device_enrollment",
        "claim_managed_node_enrollment",
        "propose_agent_intent",
        "propose_agent_diagnosis",
        "initialize_admin",
        "login_admin",
        "begin_password_login",
        "complete_password_login",
        "begin_webauthn_login",
        "complete_webauthn_login",
        "begin_oidc_login",
        "complete_oidc_login",
        "cancel_oidc_login",
        "refresh_admin_session",
        "step_up_admin",
        "logout_admin",
        "register_node",
        "process_token_heartbeat",
        "record_install_result",
        "process_heartbeat",
        "report_data_plane_status",
        "acknowledge_publication",
        "bind_network_identity",
        "report_network_link",
        "report_provider_network_link",
        "advertise_network_route",
        "create_scim_user",
        "replace_scim_user",
        "delete_scim_user",
        "create_scim_group",
        "replace_scim_group",
        "delete_scim_group",
        "attest_device_posture",
        "issue_connector_grant",
        "resolve_authoritative_services",
        "resolve_network_services_for_self",
        "validate_connector_grant",
        "claim_probe_task",
        "submit_probe_result",
        "claim_remote_exec_task",
        "finish_remote_exec_task",
        "ingest_asset_audit",
        "upsert_manifest",
        "declare_inventory",
        "update_inventory",
        "disable_provider_content",
        "create_request",
        "create_request_by_search",
        "preview_download_plan",
        "list_consumer_plans",
        "get_plan",
        "list_plan_chunks",
        "claim_plan",
        "update_chunk_progress",
        "update_chunk_progress_batch",
        "apply_plan_action",
        "create_report",
        "upsert_node_capability",
        "remove_node_capability",
    }
)

HIGH_RISK_MUTATIONS = frozenset(
    {
        "create_admin",
        "create_device_enrollment",
        "create_managed_node_enrollment",
        "reset_node_token",
        "update_node_control_policy",
        "delete_node",
        "approve_node",
        "reject_node",
        "revoke_network_identity",
        "revoke_agent_workload_token",
        "revoke_connector_grant",
        "reconcile_lifecycle_mutation",
        "change_network_route_state",
        "reconcile_network_route_mutation",
        "upsert_relay_region",
        "create_network_service",
        "update_network_service",
        "disable_network_service",
        "reconcile_network_policy_deployment",
        "activate_network_policy",
        "rollback_network_policy",
        "approve_agent_operation",
        "create_remote_exec_task",
        "upgrade_node_agent",
        "import_komari_clients",
        "activate_transfer_strategy",
        "rollback_transfer_strategy",
        "create_storage_connector",
        "save_network_domain_draft",
        "save_cloudflare_credential",
        "update_storage_connector",
        "delete_storage_connector",
        "create_overlay_preauth_key",
        "execute_device_enrollment",
        "revoke_device_enrollment",
        "failover",
        "publish_ingress",
        "rotate_ingress",
        "grant_file_node_access",
        "revoke_file_node_access",
        "activate_network_domain",
        "reconcile_network_domain_dns_mutation",
        "reconcile_network_domain_activation",
    }
)

FAIL_CLOSED_ADMIN_POSTS = frozenset(
    {"create_bootstrap_probe_task", "create_node_enrollment"}
)

OWNER_ORCHESTRATED_MUTATIONS = frozenset(
    {"onboard_managed_nodes_batch"}
)


def iter_routes(container, prefix: str = ""):
    """Expand FastAPI's lazy included routers while retaining effective paths."""
    for route in container.routes:
        if isinstance(route, APIRoute):
            yield f"{prefix}{route.path}", route
        elif hasattr(route, "original_router"):
            yield from iter_routes(
                route.original_router,
                f"{prefix}{route.include_context.prefix}",
            )


def dependency_calls(dependant):
    for child in dependant.dependencies:
        yield child.call
        yield from dependency_calls(child)


def admin_principal(*, mfa: bool, step_up: bool) -> AdminPrincipal:
    return AdminPrincipal(
        actor_id="admin_user:7:route-test",
        auth_method="oidc",
        account_id=7,
        username="route-test",
        role="platform_admin",
        permissions=permissions_for_role("platform_admin"),
        session_id="test-session",
        mfa=mfa,
        step_up=step_up,
    )


class AdminRouteMatrixTests(unittest.IsolatedAsyncioTestCase):
    def test_distribution_publication_requires_direct_node_identity(self) -> None:
        from app.api.routes.data_plane import require_direct_node_credential

        routes = [route for _, route in iter_routes(create_app().router)
                  if route.name == "acknowledge_publication"]
        self.assertEqual(len(routes), 1)
        self.assertIn(require_direct_node_credential, tuple(dependency_calls(routes[0].dependant)))

    def test_every_admin_mutation_has_an_explicit_known_permission(self) -> None:
        uncovered: list[str] = []
        legacy: list[str] = []
        for path, route in iter_routes(create_app().router):
            if not MUTATION_METHODS.intersection(route.methods or set()):
                continue
            calls = tuple(dependency_calls(route.dependant))
            policies = tuple(
                call for call in calls if hasattr(call, "required_permissions")
            )
            if any(getattr(call, "__name__", "") == "authenticate_api_key" for call in calls):
                legacy.append(f"{path}:{route.name}")
            if route.name in NON_ADMIN_MUTATIONS:
                continue
            if not policies:
                uncovered.append(f"{path}:{route.name}")
                continue
            for policy in policies:
                self.assertTrue(policy.required_permissions)
                self.assertTrue(policy.required_permissions.issubset(ALL_ADMIN_PERMISSIONS))
        self.assertEqual(legacy, [], f"legacy administrator auth remains: {legacy}")
        self.assertEqual(uncovered, [], f"mutation routes lack RBAC policy: {uncovered}")

    def test_high_risk_routes_require_step_up_and_independent_approval_header(self) -> None:
        observed: set[str] = set()
        failures: list[str] = []
        for path, route in iter_routes(create_app().router):
            if route.name not in HIGH_RISK_MUTATIONS:
                continue
            observed.add(route.name)
            calls = tuple(dependency_calls(route.dependant))
            if not any(
                getattr(call, "requires_step_up", False)
                for call in calls
                if hasattr(call, "required_permissions")
            ):
                failures.append(f"{path}:missing step-up")
            approval_headers = {
                parameter.alias
                for parameter in route.dependant.header_params
                if parameter.name == "approval_id"
            }
            if approval_headers != {"X-Approval-ID"}:
                failures.append(f"{path}:missing X-Approval-ID")
            source = inspect.getsource(route.endpoint)
            if not any(
                marker in source
                for marker in (
                    "consume_approval",
                    "consume_privileged_approval",
                    "_consume_",
                )
            ):
                failures.append(f"{path}:approval is not consumed")
        self.assertEqual(observed, set(HIGH_RISK_MUTATIONS))
        self.assertEqual(failures, [])

    def test_disabled_admin_posts_keep_step_up_without_consuming_approval(self) -> None:
        observed: set[str] = set()
        failures: list[str] = []
        for path, route in iter_routes(create_app().router):
            if route.name not in FAIL_CLOSED_ADMIN_POSTS:
                continue
            observed.add(route.name)
            calls = tuple(dependency_calls(route.dependant))
            if not any(
                getattr(call, "requires_step_up", False)
                for call in calls
                if hasattr(call, "required_permissions")
            ):
                failures.append(f"{path}:missing step-up")
            if any(parameter.name == "approval_id" for parameter in route.dependant.header_params):
                failures.append(f"{path}:must not request an approval it cannot consume")
            source = inspect.getsource(route.endpoint)
            if "consume_privileged_approval" in source or "consume_approval" in source:
                failures.append(f"{path}:must not consume approval")
        self.assertEqual(observed, set(FAIL_CLOSED_ADMIN_POSTS))
        self.assertEqual(failures, [])

    def test_owner_orchestration_requires_step_up_without_external_approval_header(self) -> None:
        observed: set[str] = set()
        failures: list[str] = []
        for path, route in iter_routes(create_app().router):
            if route.name not in OWNER_ORCHESTRATED_MUTATIONS:
                continue
            observed.add(route.name)
            calls = tuple(dependency_calls(route.dependant))
            if not any(
                getattr(call, "requires_step_up", False)
                for call in calls
                if hasattr(call, "required_permissions")
            ):
                failures.append(f"{path}:missing step-up")
            if any(
                parameter.name == "approval_id"
                for parameter in route.dependant.header_params
            ):
                failures.append(f"{path}:must create exact approvals internally")
            source = inspect.getsource(route.endpoint)
            if "service.onboard" not in source:
                failures.append(f"{path}:missing managed onboarding orchestrator")
        self.assertEqual(observed, set(OWNER_ORCHESTRATED_MUTATIONS))
        self.assertEqual(failures, [])

    async def test_asgi_high_risk_denial_matrix_has_no_provider_side_effect(self) -> None:
        original_environment = settings.environment
        original_keys = settings.api.api_keys
        settings.environment = "production"
        settings.api.api_keys = "route-matrix-api-key"
        try:
            cases = (
                ("api-key", None, SimpleNamespace(consume_approval=AsyncMock()), None),
                ("missing-mfa", admin_principal(mfa=False, step_up=True), SimpleNamespace(consume_approval=AsyncMock()), None),
                ("missing-step-up", admin_principal(mfa=True, step_up=False), SimpleNamespace(consume_approval=AsyncMock()), None),
                ("missing-approval", admin_principal(mfa=True, step_up=True), SimpleNamespace(consume_approval=AsyncMock()), ""),
                (
                    "wrong-approval",
                    admin_principal(mfa=True, step_up=True),
                    SimpleNamespace(
                        consume_approval=AsyncMock(
                            side_effect=IAMAuthorizationError(
                                "Approval does not match the privileged action"
                            )
                        )
                    ),
                    None,
                ),
                (
                    "approver-executor",
                    admin_principal(mfa=True, step_up=True),
                    SimpleNamespace(
                        consume_approval=AsyncMock(
                            side_effect=IAMAuthorizationError(
                                "Approver cannot execute the privileged action"
                            )
                        )
                    ),
                    None,
                ),
            )
            for label, principal, iam, approval_override in cases:
                with self.subTest(case=label):
                    provider = SimpleNamespace(create_preauth_key=AsyncMock())
                    app = FastAPI()
                    app.include_router(overlay_router, prefix="/api")
                    app.dependency_overrides[get_overlay_service] = lambda: provider
                    app.dependency_overrides[get_overlay_iam_service] = lambda: iam
                    if principal is not None:
                        app.dependency_overrides[get_authenticated_admin_principal] = lambda: principal
                    headers = {
                        "X-API-Key": "route-matrix-api-key",
                        "X-Approval-ID": "apr_route_matrix",
                    }
                    if approval_override == "":
                        headers.pop("X-Approval-ID")
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://control.test",
                    ) as client:
                        response = await client.post(
                            "/api/overlay/preauth-keys",
                            headers=headers,
                            json={"user_id": 1},
                        )
                    self.assertEqual(response.status_code, 403, response.text)
                    provider.create_preauth_key.assert_not_awaited()
        finally:
            settings.environment = original_environment
            settings.api.api_keys = original_keys


if __name__ == "__main__":
    unittest.main()
