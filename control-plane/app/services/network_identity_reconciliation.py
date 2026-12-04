"""Continuously reconcile bound Overlay identities with provider inventory."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.models.network import IdentityState, NetworkIdentityORM
from app.repositories.network_repo import NetworkRepository
from app.services.lifecycle_service import (
    LifecycleConflictError,
    LifecycleProviderError,
    LifecycleService,
)
from app.services.overlay_service import OverlayNode, OverlayService, OverlayServiceError


class NetworkIdentityReconciliationError(RuntimeError):
    """The provider inventory could not be reconciled safely."""


@dataclass(frozen=True)
class IdentityDrift:
    identity_id: str
    reason: str
    observation_hash: str


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _provider_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise NetworkIdentityReconciliationError(
            "Overlay provider returned an invalid timestamp"
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _metadata(row: NetworkIdentityORM) -> dict:
    try:
        value = json.loads(row.metadata_json or "{}")
    except (TypeError, ValueError):
        raise NetworkIdentityReconciliationError(
            "Bound Overlay identity metadata is invalid"
        ) from None
    if not isinstance(value, dict):
        raise NetworkIdentityReconciliationError(
            "Bound Overlay identity metadata is invalid"
        )
    return value


def _observation_hash(
    identity: NetworkIdentityORM,
    observed: OverlayNode | None,
    *,
    reason: str,
) -> str:
    """Fingerprint stable provider evidence plus the local revoke generation."""
    evidence = {
        "reason": reason,
        "provider_node_id": identity.provider_node_id,
        "local_revoked_at": (
            identity.revoked_at.isoformat() if identity.revoked_at is not None else None
        ),
        "provider": (
            None
            if observed is None
            else {
                "id": observed.id,
                "created_at": observed.created_at,
                "expiry": observed.expiry,
                "pre_auth_key_id": observed.pre_auth_key_id,
                "register_method": observed.register_method,
                "tags": observed.tags,
            }
        ),
    }
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def _drift(
    identity: NetworkIdentityORM,
    observed: OverlayNode | None,
    reason: str,
) -> IdentityDrift:
    return IdentityDrift(
        identity_id=identity.identity_id,
        reason=reason,
        observation_hash=_observation_hash(identity, observed, reason=reason),
    )


def _idempotency_key(drift: IdentityDrift) -> str:
    # Keep the reason and observation generation untruncated; trim only the
    # human-readable identity suffix to the lifecycle key's 128-byte limit.
    prefix = f"nidrec:{drift.reason}:{drift.observation_hash}:"
    return prefix + drift.identity_id[: max(0, 128 - len(prefix))]


class NetworkIdentityReconciliationService:
    """Read provider state, refresh observations, and revoke proven drift.

    Unknown provider nodes are deliberately reported but never adopted. A
    provider node can enter the trusted identity table only through the
    one-time enrollment and binding proof.
    """

    MAX_IDENTITIES = 10_000

    def __init__(
        self,
        repository: NetworkRepository,
        lifecycle: LifecycleService,
        overlay: OverlayService,
        *,
        missing_grace: timedelta = timedelta(seconds=120),
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if missing_grace.total_seconds() < 30:
            raise ValueError("identity reconciliation grace must be at least 30 seconds")
        self.repository = repository
        self.lifecycle = lifecycle
        self.overlay = overlay
        self.missing_grace = missing_grace
        self._now = now or datetime.utcnow

    def now(self) -> datetime:
        return _naive_utc(self._now())

    async def reconcile(self) -> dict[str, int]:
        try:
            provider_nodes = await self.overlay.list_nodes()
        except OverlayServiceError as exc:
            raise NetworkIdentityReconciliationError(
                "Overlay provider inventory is unavailable"
            ) from exc

        observed: dict[str, OverlayNode] = {}
        invalid_provider_nodes = 0
        for node in provider_nodes:
            if not node.id:
                invalid_provider_nodes += 1
                continue
            if node.id in observed:
                raise NetworkIdentityReconciliationError(
                    "Overlay provider returned duplicate node identities"
                )
            observed[node.id] = node

        identities = await self.repository.identities(limit=self.MAX_IDENTITIES)
        headscale_identities = [
            item for item in identities if item.provider == "headscale"
        ]
        enrollments = await self.repository.enrollments_for_identities(
            tuple(item.identity_id for item in headscale_identities),
            states=("bound", "revoke_pending", "revoked"),
            limit=self.MAX_IDENTITIES * 2,
        )
        enrollments_by_identity: dict[str, list] = {}
        for enrollment in enrollments:
            if enrollment.identity_id:
                enrollments_by_identity.setdefault(enrollment.identity_id, []).append(
                    enrollment
                )
        managed_provider_ids = {
            item.provider_node_id
            for item in headscale_identities
        }
        report = {
            "provider_nodes": len(observed),
            "managed_identities": 0,
            "refreshed": 0,
            "missing_within_grace": 0,
            "drift_detected": 0,
            "revoked": 0,
            "reconciliation_required": 0,
            "unmanaged_provider_nodes": len(set(observed) - managed_provider_ids),
            "invalid_provider_nodes": invalid_provider_nodes,
        }
        drifts: list[IdentityDrift] = []
        now = self.now()
        for identity in headscale_identities:
            if identity.state not in {
                IdentityState.BOUND.value,
                IdentityState.REVOCATION_PENDING.value,
                IdentityState.REVOKED.value,
                IdentityState.EXPIRED.value,
            }:
                continue
            report["managed_identities"] += 1
            observed_identity = observed.get(identity.provider_node_id)
            identity_enrollments = enrollments_by_identity.get(identity.identity_id, [])
            try:
                if identity.state == IdentityState.BOUND.value:
                    drift = self._reconcile_identity(
                        identity,
                        observed_identity,
                        enrollments=identity_enrollments,
                        now=now,
                    )
                else:
                    drift = self._reconcile_inactive_identity(
                        identity,
                        observed_identity,
                        now=now,
                    )
            except NetworkIdentityReconciliationError:
                drift = _drift(
                    identity,
                    observed_identity,
                    "identity_evidence_invalid",
                )
            if drift is None:
                if (
                    identity.state == IdentityState.BOUND.value
                    and observed_identity is None
                ):
                    report["missing_within_grace"] += 1
                elif identity.state == IdentityState.BOUND.value:
                    report["refreshed"] += 1
            else:
                drifts.append(drift)
                report["drift_detected"] += 1

        # Provider observations and the first missing marker must be durable
        # before a lifecycle mutation can call the provider.
        await self.repository.commit()

        for drift in drifts:
            try:
                result = await self.lifecycle.revoke_identity(
                    drift.identity_id,
                    actor="system:network-identity-reconciler",
                    idempotency_key=_idempotency_key(drift),
                )
            except (LifecycleConflictError, LifecycleProviderError):
                report["reconciliation_required"] += 1
                continue
            if result.status.value == "completed":
                report["revoked"] += 1
            else:
                report["reconciliation_required"] += 1
        return report

    def _reconcile_identity(
        self,
        identity: NetworkIdentityORM,
        observed: OverlayNode | None,
        *,
        enrollments: list,
        now: datetime,
    ) -> IdentityDrift | None:
        metadata = _metadata(identity)
        reconciliation = metadata.get("provider_reconciliation")
        if reconciliation is None:
            reconciliation = {}
        if not isinstance(reconciliation, dict):
            raise NetworkIdentityReconciliationError(
                "Bound Overlay identity reconciliation metadata is invalid"
            )

        if len(enrollments) != 1:
            reason = (
                "identity_enrollment_evidence_missing"
                if not enrollments
                else "identity_enrollment_evidence_duplicate"
            )
            return _drift(identity, observed, reason)

        if observed is None:
            missing_since = _provider_timestamp(reconciliation.get("missing_since"))
            if missing_since is None:
                reconciliation["missing_since"] = now.replace(
                    tzinfo=timezone.utc
                ).isoformat().replace("+00:00", "Z")
                reconciliation["last_result"] = "provider_node_missing"
                metadata["provider_reconciliation"] = reconciliation
                identity.metadata_json = json.dumps(
                    metadata, sort_keys=True, separators=(",", ":")
                )
                return None
            if now - missing_since < self.missing_grace:
                return None
            return _drift(identity, observed, "provider_node_missing")

        provider_expiry = _provider_timestamp(observed.expiry)
        if provider_expiry is not None and provider_expiry <= now:
            return _drift(identity, observed, "provider_node_expired")

        expected_provider_key_id = enrollments[0].provider_key_id
        if not observed.pre_auth_key_id:
            return _drift(identity, observed, "provider_preauth_key_evidence_missing")
        if observed.pre_auth_key_id != expected_provider_key_id:
            return _drift(identity, observed, "provider_preauth_key_drift")

        expected_register_method = metadata.get("register_method")
        if (
            isinstance(expected_register_method, str)
            and expected_register_method
            and observed.register_method != expected_register_method
        ):
            return _drift(identity, observed, "register_method_drift")
        expected_tags = metadata.get("tags")
        if isinstance(expected_tags, list) and (
            any(not isinstance(item, str) for item in expected_tags)
            or observed.tags != expected_tags
        ):
            return _drift(identity, observed, "provider_tags_drift")

        if "missing_since" in reconciliation:
            reconciliation.pop("missing_since", None)
            reconciliation["last_result"] = "matched"
            metadata["provider_reconciliation"] = reconciliation
            identity.metadata_json = json.dumps(
                metadata, sort_keys=True, separators=(",", ":")
            )
        identity.dns_name = observed.given_name or observed.name or identity.dns_name
        identity.addresses_json = json.dumps(
            list(dict.fromkeys(observed.ip_addresses)), separators=(",", ":")
        )
        identity.expires_at = provider_expiry
        provider_last_seen = _provider_timestamp(observed.last_seen)
        if provider_last_seen is not None:
            identity.last_seen_at = min(provider_last_seen, now)
        elif observed.online:
            identity.last_seen_at = now
        return None

    def _reconcile_inactive_identity(
        self,
        identity: NetworkIdentityORM,
        observed: OverlayNode | None,
        *,
        now: datetime,
    ) -> IdentityDrift | None:
        if observed is None:
            return None
        provider_expiry = _provider_timestamp(observed.expiry)
        if provider_expiry is not None and provider_expiry <= now:
            return None
        return _drift(identity, observed, "provider_identity_active_after_revoke")
