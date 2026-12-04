#!/usr/bin/env python3
"""Run a fail-closed staging conformance check against an enterprise provider.

The default run is read-only. Mutations require both an exact, resource-bound
confirmation and an environment marker for a disposable staging tenant.
Credentials are accepted only through provider-specific environment variables.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Mapping, Sequence

import httpx


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONTROL_PLANE_ROOT))

from app.core.enterprise_overlay_config import (  # noqa: E402
    NetBirdSettings,
    TailscaleEnterpriseSettings,
)
from app.services.enterprise_overlay_provider import (  # noqa: E402
    NetBirdProvider,
    TailscaleEnterpriseProvider,
)
from app.services.overlay_provider import (  # noqa: E402
    PROVIDER_CAPABILITY_MATRIX,
    OverlayCapability,
    OverlayCapabilityError,
    OverlayProvider,
    PolicyControlModel,
    RouteControlModel,
)
from app.services.overlay_service import (  # noqa: E402
    OverlayAuthenticationError,
    OverlayNotFoundError,
    OverlayResponseError,
    OverlayServiceError,
    OverlayTimeoutError,
    OverlayUnavailableError,
    OverlayUpstreamError,
)


SCHEMA_VERSION = "provider-staging-conformance/v1"
DISPOSABLE_STAGING_ENV = "VPSAGG_PROVIDER_CONFORMANCE_DISPOSABLE_STAGING"
DISPOSABLE_STAGING_VALUE = "I_ACKNOWLEDGE_THIS_TENANT_IS_DISPOSABLE"
TAILSCALE_TOKEN_ENV = "VPSAGG_CONFORMANCE_TAILSCALE_ACCESS_TOKEN"
NETBIRD_TOKEN_ENV = "VPSAGG_CONFORMANCE_NETBIRD_ACCESS_TOKEN"

_RESOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SENSITIVE_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "auth_key",
        "authorization",
        "credential",
        "credentials",
        "password",
        "secret",
        "token",
    }
)


class ConformanceError(Exception):
    """Controlled runner error whose code is safe to include in evidence."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class SafetyGateError(ConformanceError):
    pass


class ObservationError(ConformanceError):
    pass


@dataclass(frozen=True)
class ConformanceOptions:
    provider: str
    route_sample_limit: int = 10
    route_node_id: str | None = None
    route_prefix: str | None = None
    exercise_enrollment: bool = False
    expire_node_id: str | None = None
    confirm_route: str | None = None
    confirm_enrollment: str | None = None
    confirm_node_expiry: str | None = None

    @property
    def mutation_names(self) -> list[str]:
        names: list[str] = []
        if self.route_node_id is not None or self.route_prefix is not None:
            names.append("route_allow_deny_restore")
        if self.exercise_enrollment:
            names.append("enrollment_create_revoke")
        if self.expire_node_id is not None:
            names.append("node_expiry")
        return names


def route_confirmation(provider: str, node_id: str, prefix: str) -> str:
    canonical = _canonical_prefix(prefix)
    return f"ALLOW_DENY_RESTORE::{provider}::{node_id}::{canonical}"


def enrollment_confirmation(provider: str) -> str:
    return f"CREATE_AND_REVOKE_ENROLLMENT::{provider}"


def node_expiry_confirmation(provider: str, node_id: str) -> str:
    return f"IRREVERSIBLY_EXPIRE_NODE::{provider}::{node_id}"


def _canonical_prefix(value: str) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise SafetyGateError("invalid_route_prefix")
    try:
        return str(ipaddress.ip_network(value, strict=True))
    except ValueError:
        raise SafetyGateError("invalid_route_prefix") from None


def _resource_id(value: str | None, *, code: str) -> str:
    if value is None or not _RESOURCE_ID_RE.fullmatch(value):
        raise SafetyGateError(code)
    return value


def _confirmed(actual: str | None, expected: str) -> bool:
    return isinstance(actual, str) and hmac.compare_digest(actual, expected)


def _reference(*values: str) -> str:
    digest = hashlib.sha256("\0".join(values).encode("utf-8")).hexdigest()
    return f"sha256:{digest[:20]}"


def _safe_error_code(error: BaseException) -> str:
    if isinstance(error, ConformanceError):
        return error.code
    if isinstance(error, OverlayCapabilityError):
        return "unsupported_capability"
    if isinstance(error, OverlayAuthenticationError):
        return "provider_authentication_failed"
    if isinstance(error, OverlayNotFoundError):
        return "provider_resource_not_found"
    if isinstance(error, OverlayTimeoutError):
        return "provider_timeout"
    if isinstance(error, OverlayUnavailableError):
        return "provider_unavailable"
    if isinstance(error, OverlayResponseError):
        return "provider_response_invalid"
    if isinstance(error, OverlayUpstreamError):
        return "provider_readback_or_upstream_failed"
    if isinstance(error, OverlayServiceError):
        return "provider_operation_failed"
    if isinstance(error, (ValueError, TypeError)):
        return "invalid_configuration_or_argument"
    return "unexpected_error"


def _redact(value: Any, secrets: Sequence[str]) -> Any:
    filtered_secrets = tuple(secret for secret in secrets if len(secret) >= 4)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            normalized = key.lower().replace("-", "_")
            if normalized in _SENSITIVE_KEYS or normalized.endswith("_password"):
                result[key] = "[REDACTED]"
            else:
                result[key] = _redact(item, filtered_secrets)
        return result
    if isinstance(value, list):
        return [_redact(item, filtered_secrets) for item in value]
    if isinstance(value, tuple):
        return [_redact(item, filtered_secrets) for item in value]
    if isinstance(value, str):
        redacted = value
        for secret in filtered_secrets:
            redacted = redacted.replace(secret, "[REDACTED]")
        return redacted
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "[REDACTED]"


def render_report(report: Mapping[str, Any], secrets: Sequence[str] = ()) -> str:
    """Return deterministic single-line JSON after defense-in-depth redaction."""

    return json.dumps(
        _redact(report, secrets),
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )


class ProviderConformanceRunner:
    def __init__(
        self,
        provider: OverlayProvider,
        *,
        disposable_staging: bool,
        known_secrets: Sequence[str] = (),
    ) -> None:
        self.provider = provider
        self.disposable_staging = disposable_staging
        self._secrets = list(known_secrets)
        config = getattr(provider, "config", None)
        access_token = getattr(config, "access_token", None)
        get_secret_value = getattr(access_token, "get_secret_value", None)
        if callable(get_secret_value):
            self._secrets.append(get_secret_value())

    def _base_report(self, options: ConformanceOptions) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "provider": options.provider,
            "mode": "staging_mutation" if options.mutation_names else "read_only",
            "mutations_requested": options.mutation_names,
            "reconciliation_required": False,
            "checks": [],
        }

    @staticmethod
    def _append_failure(
        report: dict[str, Any],
        *,
        name: str,
        error: BaseException,
        reconciliation_required: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        status = "reconciliation_required" if reconciliation_required else "failed"
        check: dict[str, Any] = {
            "name": name,
            "status": status,
            "error_code": _safe_error_code(error),
        }
        if details:
            check["details"] = dict(details)
        report["checks"].append(check)
        if reconciliation_required:
            report["reconciliation_required"] = True

    def _preflight(self, options: ConformanceOptions) -> str | None:
        if options.provider not in PROVIDER_CAPABILITY_MATRIX:
            raise SafetyGateError("unsupported_provider")
        if self.provider.name != options.provider:
            raise SafetyGateError("provider_identity_mismatch")
        expected = PROVIDER_CAPABILITY_MATRIX[options.provider]
        if self.provider.capabilities != expected:
            raise SafetyGateError("capability_matrix_mismatch")
        if not 0 <= options.route_sample_limit <= 100:
            raise SafetyGateError("invalid_route_sample_limit")

        route_requested = (
            options.route_node_id is not None or options.route_prefix is not None
        )
        if options.mutation_names and not self.disposable_staging:
            raise SafetyGateError("disposable_staging_marker_required")

        canonical_prefix: str | None = None
        if route_requested:
            node_id = _resource_id(
                options.route_node_id, code="invalid_route_node_id"
            )
            if options.route_prefix is None:
                raise SafetyGateError("route_node_and_prefix_required")
            canonical_prefix = _canonical_prefix(options.route_prefix)
            route_capability = {
                RouteControlModel.APPROVAL_SET: OverlayCapability.ROUTE_APPROVAL,
                RouteControlModel.RESOURCE_TOGGLE: OverlayCapability.ROUTE_RESOURCE_TOGGLE,
            }.get(self.provider.capabilities.route_model)
            if route_capability is None:
                raise OverlayCapabilityError(
                    self.provider.name, OverlayCapability.ROUTE_APPROVAL
                )
            self.provider.capabilities.require(self.provider.name, route_capability)
            self.provider.capabilities.require(
                self.provider.name, OverlayCapability.ROUTE_READBACK
            )
            expected_confirmation = route_confirmation(
                options.provider, node_id, canonical_prefix
            )
            if not _confirmed(options.confirm_route, expected_confirmation):
                raise SafetyGateError("exact_route_confirmation_required")

        if options.exercise_enrollment:
            self.provider.capabilities.require(
                self.provider.name, OverlayCapability.ENROLLMENT_CREATE
            )
            self.provider.capabilities.require(
                self.provider.name, OverlayCapability.ENROLLMENT_REVOKE
            )
            if not _confirmed(
                options.confirm_enrollment,
                enrollment_confirmation(options.provider),
            ):
                raise SafetyGateError("exact_enrollment_confirmation_required")

        if options.expire_node_id is not None:
            node_id = _resource_id(
                options.expire_node_id, code="invalid_expiry_node_id"
            )
            self.provider.capabilities.require(
                self.provider.name, OverlayCapability.NODE_EXPIRE
            )
            self.provider.capabilities.require(
                self.provider.name, OverlayCapability.NODE_REVOKE
            )
            if not _confirmed(
                options.confirm_node_expiry,
                node_expiry_confirmation(options.provider, node_id),
            ):
                raise SafetyGateError("exact_node_expiry_confirmation_required")
        return canonical_prefix

    def _capability_check(self) -> dict[str, Any]:
        capabilities = self.provider.capabilities
        unsupported = []
        for capability in OverlayCapability:
            if capabilities.supports(capability):
                continue
            try:
                capabilities.require(self.provider.name, capability)
            except OverlayCapabilityError:
                unsupported.append(capability.value)
            else:
                raise ObservationError("unsupported_capability_did_not_fail_closed")
        return {
            "name": "capability_and_fail_closed_contract",
            "status": "passed",
            "details": {
                "policy_model": capabilities.policy_model.value,
                "route_model": capabilities.route_model.value,
                "node_revocation_model": capabilities.node_revocation_model.value,
                "supported": sorted(item.value for item in capabilities.supported),
                "unsupported_guard_count": len(unsupported),
            },
        }

    async def _read_only_checks(
        self, report: dict[str, Any], options: ConformanceOptions
    ) -> bool:
        try:
            report["checks"].append(self._capability_check())
        except Exception as exc:
            self._append_failure(report, name="capability_and_fail_closed_contract", error=exc)
            return False

        try:
            nodes = await self.provider.list_nodes()
            node_ids = [node.id for node in nodes if node.id is not None]
            if len(node_ids) != len(set(node_ids)):
                raise ObservationError("duplicate_node_identifier")
            report["checks"].append(
                {
                    "name": "node_inventory",
                    "status": "passed",
                    "details": {
                        "node_count": len(nodes),
                        "nodes_with_identifier": len(node_ids),
                        "online_count": sum(1 for node in nodes if node.online),
                    },
                }
            )
        except Exception as exc:
            self._append_failure(report, name="node_inventory", error=exc)
            return False

        if self.provider.capabilities.supports(OverlayCapability.ROUTE_READBACK):
            sampled_ids = node_ids[: options.route_sample_limit]
            try:
                available_count = 0
                enabled_count = 0
                for node_id in sampled_ids:
                    state = await self.provider.read_route_state(node_id)
                    available_count += len(state.available_routes)
                    enabled_count += len(state.enabled_routes)
                report["checks"].append(
                    {
                        "name": "route_inventory",
                        "status": "passed",
                        "details": {
                            "sampled_node_count": len(sampled_ids),
                            "sample_truncated": len(node_ids) > len(sampled_ids),
                            "available_route_count": available_count,
                            "enabled_route_count": enabled_count,
                        },
                    }
                )
            except Exception as exc:
                self._append_failure(report, name="route_inventory", error=exc)
                return False

        if self.provider.capabilities.supports(OverlayCapability.POLICY_READBACK):
            try:
                policy = await self.provider.read_policy()
                encoded = json.dumps(
                    policy,
                    ensure_ascii=True,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
                policy_count = None
                if (
                    self.provider.capabilities.policy_model
                    == PolicyControlModel.RESOURCE_COLLECTION_READ_ONLY
                    and isinstance(policy.get("policies"), list)
                ):
                    policy_count = len(policy["policies"])
                details: dict[str, Any] = {
                    "sha256": hashlib.sha256(encoded).hexdigest(),
                    "json_bytes": len(encoded),
                }
                if policy_count is not None:
                    details["policy_resource_count"] = policy_count
                report["checks"].append(
                    {"name": "policy_inventory", "status": "passed", "details": details}
                )
            except Exception as exc:
                self._append_failure(report, name="policy_inventory", error=exc)
                return False
        return True

    async def _exercise_route(
        self,
        report: dict[str, Any],
        *,
        node_id: str,
        prefix: str,
    ) -> bool:
        target = _reference(self.provider.name, "route", node_id, prefix)
        try:
            initial = await self.provider.read_route_state(node_id)
        except Exception as exc:
            self._append_failure(
                report,
                name="route_allow_deny_restore",
                error=exc,
                details={"target_ref": target, "mutation_attempted": False},
            )
            return False

        initial_enabled = set(initial.enabled_routes)
        originally_enabled = prefix in initial_enabled
        exercise_error: BaseException | None = None
        restore_error: BaseException | None = None
        mutation_attempted = False
        try:
            mutation_attempted = True
            await self.provider.set_route_approval(
                node_id, prefix, enabled=not originally_enabled
            )
            interim = await self.provider.read_route_state(node_id)
            if (prefix in set(interim.enabled_routes)) is originally_enabled:
                raise ObservationError("route_transition_readback_mismatch")
        except Exception as exc:
            exercise_error = exc
        finally:
            if mutation_attempted:
                try:
                    await self.provider.set_route_approval(
                        node_id, prefix, enabled=originally_enabled
                    )
                    restored = await self.provider.read_route_state(node_id)
                    if set(restored.enabled_routes) != initial_enabled:
                        raise ObservationError("route_restore_readback_mismatch")
                except Exception as exc:
                    restore_error = exc

        details = {
            "target_ref": target,
            "initially_enabled": originally_enabled,
            "transition_order": (
                ["deny", "allow"] if originally_enabled else ["allow", "deny"]
            ),
            "restore_verified": restore_error is None,
        }
        if restore_error is not None:
            self._append_failure(
                report,
                name="route_allow_deny_restore",
                error=restore_error,
                reconciliation_required=True,
                details=details,
            )
            return False
        if exercise_error is not None:
            self._append_failure(
                report,
                name="route_allow_deny_restore",
                error=exercise_error,
                details=details,
            )
            return False
        report["checks"].append(
            {"name": "route_allow_deny_restore", "status": "passed", "details": details}
        )
        return True

    async def _exercise_enrollment(self, report: dict[str, Any]) -> bool:
        try:
            enrollment = await self.provider.create_node_enrollment()
        except Exception as exc:
            # A timeout or malformed create response can leave an unknown live key.
            self._append_failure(
                report,
                name="enrollment_create_revoke",
                error=exc,
                reconciliation_required=True,
                details={"create_attempted": True, "revocation_verified": False},
            )
            return False

        self._secrets.append(enrollment.auth_key)
        try:
            await self.provider.revoke_enrollment(enrollment.provider_key_id)
            if not await self.provider.enrollment_is_revoked(enrollment.provider_key_id):
                raise ObservationError("enrollment_revocation_readback_mismatch")
        except Exception as exc:
            self._append_failure(
                report,
                name="enrollment_create_revoke",
                error=exc,
                reconciliation_required=True,
                details={"create_succeeded": True, "revocation_verified": False},
            )
            return False
        report["checks"].append(
            {
                "name": "enrollment_create_revoke",
                "status": "passed",
                "details": {"create_succeeded": True, "revocation_verified": True},
            }
        )
        return True

    async def _exercise_node_expiry(
        self, report: dict[str, Any], *, node_id: str
    ) -> bool:
        target = _reference(self.provider.name, "node_expiry", node_id)
        try:
            if await self.provider.node_is_revoked(node_id):
                raise ObservationError("node_missing_or_already_revoked")
        except Exception as exc:
            self._append_failure(
                report,
                name="node_expiry",
                error=exc,
                details={"target_ref": target, "expiry_attempted": False},
            )
            return False
        try:
            await self.provider.expire_node(node_id)
            if not await self.provider.node_is_revoked(node_id):
                raise ObservationError("node_expiry_readback_mismatch")
        except Exception as exc:
            self._append_failure(
                report,
                name="node_expiry",
                error=exc,
                reconciliation_required=True,
                details={"target_ref": target, "expiry_attempted": True},
            )
            return False
        report["checks"].append(
            {
                "name": "node_expiry",
                "status": "passed",
                "details": {"target_ref": target, "expiry_verified": True},
            }
        )
        return True

    async def run(self, options: ConformanceOptions) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        started = time.monotonic()
        report = self._base_report(options)
        canonical_prefix: str | None
        try:
            canonical_prefix = self._preflight(options)
            report["checks"].append(
                {
                    "name": "mutation_safety_gate",
                    "status": "passed",
                    "details": {
                        "disposable_staging_verified": bool(options.mutation_names),
                        "confirmed_mutation_count": len(options.mutation_names),
                    },
                }
            )
        except Exception as exc:
            self._append_failure(report, name="mutation_safety_gate", error=exc)
            return self._finish(report, started_at=started_at, started=started)

        if not await self._read_only_checks(report, options):
            return self._finish(report, started_at=started_at, started=started)

        if canonical_prefix is not None:
            assert options.route_node_id is not None
            if not await self._exercise_route(
                report,
                node_id=options.route_node_id,
                prefix=canonical_prefix,
            ):
                return self._finish(report, started_at=started_at, started=started)
        if options.exercise_enrollment:
            if not await self._exercise_enrollment(report):
                return self._finish(report, started_at=started_at, started=started)
        if options.expire_node_id is not None:
            if not await self._exercise_node_expiry(
                report, node_id=options.expire_node_id
            ):
                return self._finish(report, started_at=started_at, started=started)
        return self._finish(report, started_at=started_at, started=started)

    def _finish(
        self,
        report: dict[str, Any],
        *,
        started_at: datetime,
        started: float,
    ) -> dict[str, Any]:
        if report["reconciliation_required"]:
            result = "reconciliation_required"
        elif any(check["status"] != "passed" for check in report["checks"]):
            result = "failed"
        else:
            result = "passed"
        report["result"] = result
        report["started_at"] = started_at.isoformat().replace("+00:00", "Z")
        report["finished_at"] = datetime.now(timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )
        report["duration_ms"] = max(0, int((time.monotonic() - started) * 1000))
        return _redact(report, self._secrets)


def _required_environment(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name)
    if value is None or not value:
        raise ConformanceError("missing_required_environment")
    return value


def _environment_float(
    environ: Mapping[str, str], name: str, default: float
) -> float:
    raw = environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ConformanceError("invalid_environment_configuration") from None


def _environment_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConformanceError("invalid_environment_configuration") from None


def _environment_string_tuple(
    environ: Mapping[str, str],
    name: str,
    *,
    required: bool = False,
) -> tuple[str, ...]:
    raw = environ.get(name)
    if raw is None:
        if required:
            raise ConformanceError("missing_required_environment")
        return ()
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ConformanceError("invalid_environment_configuration") from None
    if not isinstance(parsed, list) or any(not isinstance(item, str) for item in parsed):
        raise ConformanceError("invalid_environment_configuration")
    return tuple(parsed)


def build_provider(
    provider_name: str,
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> OverlayProvider:
    """Construct an existing adapter; credential values have no CLI equivalent."""

    environment = os.environ if environ is None else environ
    if provider_name == "tailscale_enterprise":
        config = TailscaleEnterpriseSettings(
            tailnet=_required_environment(
                environment, "VPSAGG_CONFORMANCE_TAILSCALE_TAILNET"
            ),
            access_token=_required_environment(environment, TAILSCALE_TOKEN_ENV),
            timeout_seconds=_environment_float(
                environment, "VPSAGG_CONFORMANCE_TAILSCALE_TIMEOUT_SECONDS", 5.0
            ),
            enrollment_expiration_seconds=_environment_int(
                environment,
                "VPSAGG_CONFORMANCE_TAILSCALE_ENROLLMENT_EXPIRATION_SECONDS",
                900,
            ),
            enrollment_tags=_environment_string_tuple(
                environment,
                "VPSAGG_CONFORMANCE_TAILSCALE_ENROLLMENT_TAGS",
                required=True,
            ),
        )
        return TailscaleEnterpriseProvider(config, transport=transport)
    if provider_name == "netbird":
        config = NetBirdSettings(
            api_url=environment.get(
                "VPSAGG_CONFORMANCE_NETBIRD_API_URL", "https://api.netbird.io/api"
            ),
            management_url=environment.get(
                "VPSAGG_CONFORMANCE_NETBIRD_MANAGEMENT_URL",
                "https://api.netbird.io",
            ),
            access_token=_required_environment(environment, NETBIRD_TOKEN_ENV),
            auth_scheme=environment.get(
                "VPSAGG_CONFORMANCE_NETBIRD_AUTH_SCHEME", "token"
            ),
            timeout_seconds=_environment_float(
                environment, "VPSAGG_CONFORMANCE_NETBIRD_TIMEOUT_SECONDS", 5.0
            ),
            enrollment_expiration_seconds=_environment_int(
                environment,
                "VPSAGG_CONFORMANCE_NETBIRD_ENROLLMENT_EXPIRATION_SECONDS",
                86400,
            ),
            enrollment_group_ids=_environment_string_tuple(
                environment, "VPSAGG_CONFORMANCE_NETBIRD_ENROLLMENT_GROUP_IDS"
            ),
            enrollment_key_name=environment.get(
                "VPSAGG_CONFORMANCE_NETBIRD_ENROLLMENT_KEY_NAME",
                "vpsaggregation conformance enrollment",
            ),
        )
        return NetBirdProvider(config, transport=transport)
    raise ConformanceError("unsupported_provider")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--provider", choices=("tailscale_enterprise", "netbird"), required=True
    )
    parser.add_argument(
        "--route-sample-limit",
        type=int,
        default=10,
        help="Maximum nodes for read-only authoritative route inventory (0-100)",
    )
    parser.add_argument("--route-node-id", help="Disposable canary route advertiser")
    parser.add_argument("--route-prefix", help="Dedicated canonical canary subnet")
    parser.add_argument("--exercise-enrollment", action="store_true")
    parser.add_argument("--expire-node-id", help="Disposable canary node to expire")
    parser.add_argument("--confirm-route", help="Exact resource-bound route confirmation")
    parser.add_argument(
        "--confirm-enrollment", help="Exact enrollment create/revoke confirmation"
    )
    parser.add_argument(
        "--confirm-node-expiry", help="Exact irreversible node-expiry confirmation"
    )
    return parser


def _bootstrap_failure(provider_name: str, error: BaseException) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "schema_version": SCHEMA_VERSION,
        "provider": provider_name,
        "mode": "configuration",
        "mutations_requested": [],
        "reconciliation_required": False,
        "checks": [
            {
                "name": "provider_configuration",
                "status": "failed",
                "error_code": _safe_error_code(error),
            }
        ],
        "result": "failed",
        "started_at": now,
        "finished_at": now,
        "duration_ms": 0,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    environment = os.environ
    credential = environment.get(
        TAILSCALE_TOKEN_ENV if args.provider == "tailscale_enterprise" else NETBIRD_TOKEN_ENV,
        "",
    )
    try:
        provider = build_provider(args.provider, environ=environment)
        disposable_staging = hmac.compare_digest(
            environment.get(DISPOSABLE_STAGING_ENV, ""), DISPOSABLE_STAGING_VALUE
        )
        runner = ProviderConformanceRunner(
            provider,
            disposable_staging=disposable_staging,
            known_secrets=(credential,),
        )
        report = asyncio.run(
            runner.run(
                ConformanceOptions(
                    provider=args.provider,
                    route_sample_limit=args.route_sample_limit,
                    route_node_id=args.route_node_id,
                    route_prefix=args.route_prefix,
                    exercise_enrollment=args.exercise_enrollment,
                    expire_node_id=args.expire_node_id,
                    confirm_route=args.confirm_route,
                    confirm_enrollment=args.confirm_enrollment,
                    confirm_node_expiry=args.confirm_node_expiry,
                )
            )
        )
    except Exception as exc:
        report = _bootstrap_failure(args.provider, exc)
    print(render_report(report, (credential,)))
    if report["result"] == "passed":
        return 0
    if report["result"] == "reconciliation_required":
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
