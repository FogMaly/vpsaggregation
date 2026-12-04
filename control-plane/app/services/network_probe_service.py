"""Control-plane allowlisting, budgeting, claim, and evidence workflows for probes."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from app.core.enums import NodeStatus
from app.models.network import IdentityState, LinkPathType, NetworkLinkReport
from app.models.network_probe import (
    NetworkPathExplanationResponse,
    NetworkPathTransitionORM,
    NetworkPathTransitionResponse,
    NetworkProbeBudgetORM,
    NetworkProbeResultReport,
    NetworkProbeSampleORM,
    NetworkProbeSampleResponse,
    NetworkProbeTaskClaimResponse,
    NetworkProbeTaskCreate,
    NetworkProbeTaskCreatedResponse,
    NetworkProbeTaskORM,
    NetworkProbeTaskResponse,
    NetworkProbeTimeSeriesResponse,
    ProbeTaskState,
    ProbeTransitionScope,
)
from app.repositories.network_probe_repo import NetworkProbeRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.network_service import NETWORK_ELIGIBLE_STATUSES, NetworkService


class NetworkProbeNotFound(LookupError):
    pass


class NetworkProbeConflict(ValueError):
    pass


class NetworkProbeAuthorization(ValueError):
    pass


class NetworkProbeBudgetExceeded(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.utcnow()


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _loads(value: str, fallback: Any) -> Any:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback
    return parsed


def _node_status(node) -> str:
    raw = getattr(node, "status", NodeStatus.DRAFT)
    return raw.value if hasattr(raw, "value") else str(raw)


class NetworkProbeService:
    DEFAULT_WINDOW_SECONDS = 60
    DEFAULT_WINDOW_COST = 60
    CLAIM_LEASE_MARGIN_SECONDS = 10

    def __init__(
        self,
        repo: NetworkProbeRepository,
        network_repo: NetworkRepository,
        node_repo: NodeRepository,
    ) -> None:
        self.repo = repo
        self.network_repo = network_repo
        self.node_repo = node_repo

    async def create_task(
        self,
        payload: NetworkProbeTaskCreate,
        *,
        actor: str,
        now: datetime | None = None,
    ) -> NetworkProbeTaskCreatedResponse:
        now = now or _utcnow()
        # The per-source advisory lock also serializes a first budget window and
        # concurrent retries of the same idempotency key across API replicas.
        await self.repo.lock_budget_window(payload.source_node_id)
        existing = await self.repo.task_by_idempotency(payload.idempotency_key)
        if existing is not None:
            budget = await self.repo.active_budget(existing.source_node_id, now)
            return self.created_response(existing, budget)

        source = await self.node_repo.get_by_node_id(payload.source_node_id)
        target = await self.node_repo.get_by_node_id(payload.target_node_id)
        if source is None or target is None:
            raise NetworkProbeNotFound("probe source or target node was not found")
        if _node_status(source) not in NETWORK_ELIGIBLE_STATUSES or _node_status(target) not in NETWORK_ELIGIBLE_STATUSES:
            raise NetworkProbeConflict("probe source and target must be active nodes")

        await self._active_identity(payload.source_node_id, "headscale", now)
        target_identity = await self._active_identity(payload.target_node_id, "headscale", now)
        addresses = _loads(target_identity.addresses_json, [])
        target_address = None
        for value in addresses:
            if not isinstance(value, str):
                continue
            try:
                address = ipaddress.ip_address(value)
            except ValueError:
                continue
            # A control-plane verified Overlay identity is the allowlist. The
            # 100.64.0.0/10 carrier-grade range is not classified as private
            # by every Python version, so do not use is_private here.
            if address.version == 4 and address in ipaddress.ip_network("100.64.0.0/10"):
                target_address = str(address)
                break
            if address.version == 6 and address in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
                target_address = str(address)
                break
        if target_address is None:
            raise NetworkProbeConflict("target has no verified private Overlay address")

        cost = payload.packet_count + len(payload.mtu_probe_sizes)
        if payload.kind.value == "ping_netcheck":
            cost += 5
        budget = await self._get_or_create_budget(payload.source_node_id, now)
        if not await self.repo.spend_budget(budget.budget_id, cost, now):
            raise NetworkProbeBudgetExceeded("active probe budget is exhausted")
        budget.used_cost += cost

        task = NetworkProbeTaskORM(
            task_id=_id("probe"),
            source_node_id=payload.source_node_id,
            target_node_id=payload.target_node_id,
            provider="headscale",
            target_provider_node_id=target_identity.provider_node_id,
            target_address=target_address,
            kind=payload.kind.value,
            packet_count=payload.packet_count,
            timeout_seconds=payload.timeout_seconds,
            mtu_probe_sizes_json=_dumps(payload.mtu_probe_sizes),
            budget_cost=cost,
            budget_id=budget.budget_id,
            state=ProbeTaskState.QUEUED.value,
            idempotency_key=payload.idempotency_key,
            expires_at=now + timedelta(seconds=payload.ttl_seconds),
            created_by=actor,
            created_at=now,
        )
        self.repo.add(task)
        await self.repo.flush()
        return self.created_response(task, budget)

    async def _get_or_create_budget(self, source_node_id: str, now: datetime):
        await self.repo.lock_budget_window(source_node_id)
        budget = await self.repo.active_budget(source_node_id, now)
        if budget is not None:
            return budget
        window_start = now.replace(second=0, microsecond=0)
        budget = NetworkProbeBudgetORM(
            budget_id=_id("pbudget"),
            source_node_id=source_node_id,
            window_started_at=window_start,
            window_ends_at=window_start + timedelta(seconds=self.DEFAULT_WINDOW_SECONDS),
            max_cost=self.DEFAULT_WINDOW_COST,
            used_cost=0,
            updated_at=now,
        )
        self.repo.add(budget)
        await self.repo.flush()
        return budget

    async def _active_identity(self, node_id: str, provider: str, now: datetime):
        identities = await self.network_repo.identities(node_id=node_id, limit=1000)
        identity = next(
            (
                item
                for item in identities
                if item.provider == provider
                and item.state == IdentityState.BOUND.value
                and (item.expires_at is None or item.expires_at > now)
            ),
            None,
        )
        if identity is None:
            raise NetworkProbeConflict("both nodes require active Headscale identities")
        return identity

    async def claim(
        self,
        source_node_id: str,
        *,
        now: datetime | None = None,
    ) -> NetworkProbeTaskClaimResponse | None:
        now = now or _utcnow()
        await self.repo.expire_tasks(source_node_id, now)
        # Conditional update makes the claim atomic across API replicas. A
        # conflicting replica simply retries the next bounded candidate lookup.
        for _ in range(3):
            task = await self.repo.claim_candidate(source_node_id, now)
            if task is None:
                return None
            try:
                source_identity = await self._active_identity(source_node_id, task.provider, now)
                target_identity = await self._active_identity(task.target_node_id, task.provider, now)
            except NetworkProbeConflict:
                await self.repo.invalidate_task(task.task_id, "identity_not_active")
                continue
            target_addresses = _loads(target_identity.addresses_json, [])
            if (
                source_identity.provider != task.provider
                or target_identity.provider_node_id != task.target_provider_node_id
                or task.target_address not in target_addresses
            ):
                await self.repo.invalidate_task(task.task_id, "identity_binding_changed")
                continue
            lease_seconds = self.expected_execution_seconds(task)
            if task.expires_at <= now + timedelta(seconds=lease_seconds):
                await self.repo.invalidate_task(task.task_id, "insufficient_task_ttl")
                continue
            token = secrets.token_urlsafe(32)
            claim_expires_at = now + timedelta(seconds=lease_seconds)
            if await self.repo.claim_task(
                task.task_id,
                now=now,
                claim_expires_at=claim_expires_at,
                claim_token_hash=hashlib.sha256(token.encode()).hexdigest(),
            ):
                return NetworkProbeTaskClaimResponse(
                    task_id=task.task_id,
                    provider=task.provider,
                    target_provider_node_id=task.target_provider_node_id,
                    target_address=task.target_address,
                    kind=task.kind,
                    packet_count=task.packet_count,
                    timeout_seconds=task.timeout_seconds,
                    mtu_probe_sizes=_loads(task.mtu_probe_sizes_json, []),
                    expires_at=task.expires_at,
                    claim_expires_at=claim_expires_at,
                    claim_token=token,
                )
        return None

    @classmethod
    def expected_execution_seconds(cls, task: NetworkProbeTaskORM) -> int:
        mtu_count = len(_loads(task.mtu_probe_sizes_json, []))
        ping_seconds = task.packet_count * (task.timeout_seconds + 1) + 2
        mtu_seconds = mtu_count * (task.timeout_seconds + 2)
        netcheck_seconds = 15 if task.kind == "ping_netcheck" else 0
        return ping_seconds + mtu_seconds + netcheck_seconds + cls.CLAIM_LEASE_MARGIN_SECONDS

    async def submit(
        self,
        source_node_id: str,
        task_id: str,
        payload: NetworkProbeResultReport,
        *,
        now: datetime | None = None,
    ) -> NetworkProbeSampleResponse:
        now = now or _utcnow()
        await self.repo.lock_probe_submission(task_id)
        task = await self.repo.task_for_update(task_id)
        if task is None or task.source_node_id != source_node_id:
            raise NetworkProbeNotFound("probe task was not found")
        existing_sample = await self.repo.sample_for_task(task_id)
        if existing_sample is not None:
            if task.state not in {ProbeTaskState.COMPLETED.value, ProbeTaskState.FAILED.value}:
                raise NetworkProbeConflict("probe task and stored result state disagree")
            # Idempotent retry still proves possession of the original claim;
            # the database keeps only its hash after completion.
            token_hash = hashlib.sha256(payload.claim_token.get_secret_value().encode()).hexdigest()
            if not task.claim_token_hash or not secrets.compare_digest(task.claim_token_hash, token_hash):
                raise NetworkProbeAuthorization("invalid probe claim token")
            return self.sample_response(existing_sample)
        if task.state != ProbeTaskState.CLAIMED.value:
            raise NetworkProbeConflict("probe task is not claimed")
        if task.expires_at <= now or task.claim_expires_at is None or task.claim_expires_at <= now:
            raise NetworkProbeConflict("probe task or claim has expired")
        token_hash = hashlib.sha256(payload.claim_token.get_secret_value().encode()).hexdigest()
        if not task.claim_token_hash or not secrets.compare_digest(task.claim_token_hash, token_hash):
            raise NetworkProbeAuthorization("invalid probe claim token")
        observed_at = _naive_utc(payload.observed_at)
        if task.claimed_at is None or observed_at < task.claimed_at - timedelta(seconds=2) or observed_at > now + timedelta(seconds=2):
            raise NetworkProbeConflict("probe timestamp is outside its claim window")
        if payload.ping_attempts > task.packet_count:
            raise NetworkProbeConflict("probe result exceeded the controller packet allowance")
        allowed_sizes = set(_loads(task.mtu_probe_sizes_json, []))
        if not set(payload.mtu_successful_sizes).issubset(allowed_sizes):
            raise NetworkProbeConflict("probe result contains an unapproved MTU size")

        reason_code, explanation = self.explain(payload)
        previous = await self.repo.latest_sample(task.source_node_id, task.target_node_id)
        sample = NetworkProbeSampleORM(
            sample_id=_id("psample"),
            task_id=task.task_id,
            source_node_id=task.source_node_id,
            target_node_id=task.target_node_id,
            path_type=payload.path_type.value,
            reason_code=reason_code,
            explanation=explanation,
            relay_region=payload.relay_region,
            endpoint=payload.endpoint,
            rtt_ms=payload.rtt_ms,
            jitter_ms=payload.jitter_ms,
            packet_loss_pct=payload.packet_loss_pct,
            mtu=payload.mtu,
            nat_mapping_v4=payload.nat_mapping_v4,
            nat_mapping_v6=payload.nat_mapping_v6,
            mapping_varies_by_destination=payload.mapping_varies_by_destination,
            udp_available=payload.udp_available,
            ipv4_available=payload.ipv4_available,
            ipv6_available=payload.ipv6_available,
            preferred_relay=payload.preferred_relay,
            successful=payload.successful,
            evidence_json=_dumps(payload.evidence()),
            observed_at=observed_at,
            created_at=now,
        )
        self.repo.add(sample)
        await self.repo.flush()

        transition_sequence = 0
        if previous is not None and previous.path_type != payload.path_type.value:
            self.repo.add(
                NetworkPathTransitionORM(
                    transition_id=_id("ptrans"),
                    sample_id=sample.sample_id,
                    source_node_id=task.source_node_id,
                    target_node_id=task.target_node_id,
                    from_path=previous.path_type,
                    to_path=payload.path_type.value,
                    scope=ProbeTransitionScope.BETWEEN_PROBES.value,
                    sequence=transition_sequence,
                    reason_code=reason_code,
                    evidence_json=_dumps(payload.evidence()),
                    observed_at=observed_at,
                )
            )
            transition_sequence += 1
        path_sequence = [item.value for item in payload.path_sequence]
        for from_path, to_path in zip(path_sequence, path_sequence[1:]):
            if from_path == to_path:
                continue
            self.repo.add(
                NetworkPathTransitionORM(
                    transition_id=_id("ptrans"),
                    sample_id=sample.sample_id,
                    source_node_id=task.source_node_id,
                    target_node_id=task.target_node_id,
                    from_path=from_path,
                    to_path=to_path,
                    scope=ProbeTransitionScope.WITHIN_PROBE.value,
                    sequence=transition_sequence,
                    reason_code="nat_traversal_converged" if to_path == LinkPathType.DIRECT.value else reason_code,
                    evidence_json=_dumps({"path_sequence": path_sequence}),
                    observed_at=observed_at,
                )
            )
            transition_sequence += 1

        task.state = ProbeTaskState.COMPLETED.value if payload.successful else ProbeTaskState.FAILED.value
        task.completed_at = now
        task.error_code = payload.error_code
        task.claim_expires_at = None
        await self.repo.flush()

        # Preserve compatibility with the current-link snapshot while the
        # append-only sample remains the source for history and explanation.
        network = NetworkService(self.network_repo, self.node_repo)
        await network.report_link(
            source_node_id=task.source_node_id,
            target_node_id=task.target_node_id,
            payload=NetworkLinkReport(
                path_type=payload.path_type,
                relay_region=payload.relay_region,
                endpoint=payload.endpoint,
                rtt_ms=payload.rtt_ms,
                jitter_ms=payload.jitter_ms,
                packet_loss_pct=payload.packet_loss_pct,
                mtu=payload.mtu,
                successful=payload.successful,
                observed_at=observed_at,
                metadata={"source": "budgeted_active_probe", "sample_id": sample.sample_id},
            ),
        )
        return self.sample_response(sample)

    @staticmethod
    def explain(payload: NetworkProbeResultReport) -> tuple[str, str]:
        if not payload.successful or payload.ping_replies == 0:
            if payload.udp_available is False:
                return "udp_unavailable", "No probe reply was received and UDP connectivity was unavailable."
            return "peer_unreachable", "No approved Overlay probe reply was received before the task timeout."
        if payload.path_type == LinkPathType.DIRECT:
            if LinkPathType.RELAY in payload.path_sequence:
                return "nat_traversal_converged", "The connection began through a relay, then NAT traversal established a direct endpoint."
            return "direct_endpoint_observed", "The peer replied through a direct Overlay endpoint."
        if payload.path_type == LinkPathType.RELAY:
            if payload.peer_relay_replies:
                return "peer_relay_selected", "Direct NAT traversal was not observed; replies used a peer relay."
            if payload.mapping_varies_by_destination is True:
                return "endpoint_dependent_nat", "Replies stayed on DERP while NAT mappings varied by destination."
            if payload.udp_available is False:
                return "udp_blocked", "Replies used DERP because UDP connectivity was unavailable."
            return "direct_path_not_established", "Replies used DERP and no direct endpoint was established within the approved probe budget."
        return "path_unclassified", "The peer replied, but the client could not classify the Overlay path."

    async def time_series(
        self,
        source_node_id: str,
        target_node_id: str,
        *,
        since: datetime | None,
        until: datetime | None,
        limit: int,
    ) -> NetworkProbeTimeSeriesResponse:
        if source_node_id == target_node_id:
            raise NetworkProbeConflict("source and target must differ")
        if await self.node_repo.get_by_node_id(source_node_id) is None or await self.node_repo.get_by_node_id(target_node_id) is None:
            raise NetworkProbeNotFound("node pair was not found")
        if since and until and since > until:
            raise NetworkProbeConflict("since must not be after until")
        since = _naive_utc(since) if since else None
        until = _naive_utc(until) if until else None
        samples = await self.repo.samples(source_node_id, target_node_id, since=since, until=until, limit=limit)
        transitions = await self.repo.transitions(source_node_id, target_node_id, since=since, until=until, limit=limit)
        return NetworkProbeTimeSeriesResponse(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            samples=[self.sample_response(item) for item in reversed(samples)],
            transitions=[self.transition_response(item) for item in reversed(transitions)],
        )

    async def path_explanation(self, source_node_id: str, target_node_id: str) -> NetworkPathExplanationResponse:
        if source_node_id == target_node_id:
            raise NetworkProbeConflict("source and target must differ")
        sample = await self.repo.latest_sample(source_node_id, target_node_id)
        if sample is None:
            raise NetworkProbeNotFound("no active-probe evidence exists for this node pair")
        transitions = await self.repo.transitions(source_node_id, target_node_id, since=None, until=None, limit=10)
        return NetworkPathExplanationResponse(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            current_path=sample.path_type,
            reason_code=sample.reason_code,
            explanation=sample.explanation,
            evidence=_loads(sample.evidence_json, {}),
            observed_at=sample.observed_at,
            recent_transitions=[self.transition_response(item) for item in transitions],
        )

    @staticmethod
    def task_response(task: NetworkProbeTaskORM) -> NetworkProbeTaskResponse:
        return NetworkProbeTaskResponse(
            task_id=task.task_id,
            source_node_id=task.source_node_id,
            target_node_id=task.target_node_id,
            provider=task.provider,
            target_provider_node_id=task.target_provider_node_id,
            kind=task.kind,
            packet_count=task.packet_count,
            timeout_seconds=task.timeout_seconds,
            mtu_probe_sizes=_loads(task.mtu_probe_sizes_json, []),
            budget_cost=task.budget_cost,
            state=task.state,
            expires_at=task.expires_at,
            attempts=task.attempts,
            max_attempts=task.max_attempts,
            created_by=task.created_by,
            created_at=task.created_at,
            claimed_at=task.claimed_at,
            completed_at=task.completed_at,
            error_code=task.error_code,
        )

    @classmethod
    def created_response(cls, task: NetworkProbeTaskORM, budget) -> NetworkProbeTaskCreatedResponse:
        base = cls.task_response(task).model_dump()
        remaining = max(0, budget.max_cost - budget.used_cost) if budget is not None else 0
        return NetworkProbeTaskCreatedResponse(
            **base,
            budget_remaining=remaining,
            budget_window_ends_at=budget.window_ends_at if budget is not None else task.expires_at,
        )

    @staticmethod
    def sample_response(item: NetworkProbeSampleORM) -> NetworkProbeSampleResponse:
        return NetworkProbeSampleResponse(
            sample_id=item.sample_id,
            task_id=item.task_id,
            source_node_id=item.source_node_id,
            target_node_id=item.target_node_id,
            path_type=item.path_type,
            reason_code=item.reason_code,
            explanation=item.explanation,
            relay_region=item.relay_region,
            endpoint=item.endpoint,
            rtt_ms=item.rtt_ms,
            jitter_ms=item.jitter_ms,
            packet_loss_pct=item.packet_loss_pct,
            mtu=item.mtu,
            nat_mapping_v4=item.nat_mapping_v4,
            nat_mapping_v6=item.nat_mapping_v6,
            mapping_varies_by_destination=item.mapping_varies_by_destination,
            udp_available=item.udp_available,
            ipv4_available=item.ipv4_available,
            ipv6_available=item.ipv6_available,
            preferred_relay=item.preferred_relay,
            successful=item.successful,
            evidence=_loads(item.evidence_json, {}),
            observed_at=item.observed_at,
        )

    @staticmethod
    def transition_response(item: NetworkPathTransitionORM) -> NetworkPathTransitionResponse:
        return NetworkPathTransitionResponse(
            transition_id=item.transition_id,
            sample_id=item.sample_id,
            source_node_id=item.source_node_id,
            target_node_id=item.target_node_id,
            from_path=item.from_path,
            to_path=item.to_path,
            scope=item.scope,
            sequence=item.sequence,
            reason_code=item.reason_code,
            evidence=_loads(item.evidence_json, {}),
            observed_at=item.observed_at,
        )
