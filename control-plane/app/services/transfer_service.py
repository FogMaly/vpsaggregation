"""
Transfer request and download-plan service.
"""
from __future__ import annotations

import ipaddress
import json
import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, List, Optional
from urllib.parse import quote, unquote, urlsplit

from app.agent.data_endpoint_policy import (
    has_reverse_relay_path,
    is_reverse_relay_endpoint,
    data_endpoint_path_type,
    data_endpoint_transport_security,
    is_overlay_address,
    is_safe_data_endpoint,
)
from app.core.config import settings
from app.core.node_egress_policy import node_roles
from app.core.node_credentials import (
    NodeCredentialError,
    NodeCredentialManager,
    NodeCredentialRecoveryError,
)
from app.models.landing import MAX_LANDING_PATH
from app.models.node import NodeORM
from app.models.network import IdentityState
from app.models.transfer import (
    MAX_TRANSFER_STREAMS,
    DownloadPlanResponse,
    TransferChunkProgressBatchCreate,
    TransferChunkProgressBatchResponse,
    TransferChunkProgressCreate,
    TransferChunkResponse,
    TransferCandidateImpact,
    TransferCandidateProvider,
    TransferCandidateResponse,
    TransferRejectedProvider,
    TransferFailureSummary,
    TransferOverviewMetrics,
    TransferOverviewResponse,
    TransferProviderSummary,
    TransferReportCreate,
    TransferReportResponse,
    TransferRequestBySearchCreate,
    TransferStrategyImpactItem,
    TransferStrategyImpactResponse,
    TransferRequestCreate,
    TransferRequestResponse,
    TransferPlanPreviewResponse,
)
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.landing_repo import FileLandingRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.strategy_repo import TransferStrategyRepository
from app.repositories.transfer_repo import (
    DownloadPlanRepository,
    TransferChunkRepository,
    TransferReportRepository,
    TransferRequestRepository,
)
from app.services.provider_selection_service import ProviderSelectionService
from app.services.file_access_service import (
    AuthoritativeManifestAccessService,
    ManifestAccessAuthorizer,
    TransferAuthorizationError,
)
from app.services.strategy_service import StrategyService
from app.services.data_plane_status_service import (
    DataPlaneStatusError,
    DataPlaneStatusService,
)
from app.services.transfer_planner import SizeAwareTransferPlanner, TransferProvider
from app.services.transfer_rate_policy import (
    TransferLinkObservation,
    TransferLinkSnapshot,
    TransferRateAllocation,
    TransferRatePolicy,
)


class PlanRetryBudgetExhausted(RuntimeError):
    """A claim closed a plan that used all attempts; the caller must commit."""


@dataclass(frozen=True)
class _TransferDecision:
    manifest: object
    plan: object
    selected: tuple[object, ...]
    rate_allocations: dict[str, TransferRateAllocation]
    primary_provider_ids: frozenset[str] = frozenset()
    primary_evidence: dict[str, "_ProviderPrimaryEvidence"] | None = None
    aggregate_rate_allocation: TransferRateAllocation | None = None


@dataclass(frozen=True)
class _ProviderPrimaryEvidence:
    provider_id: str
    tier: str
    measured_healthy: bool
    transport: str
    throughput_mbps: float | None
    recent_sample_count: int
    recent_success_count: int
    recent_bytes: int
    failure_rate: float | None
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "tier": self.tier,
            "measured_healthy": self.measured_healthy,
            "transport": self.transport,
            "throughput_mbps": self.throughput_mbps,
            "recent_sample_count": self.recent_sample_count,
            "recent_success_count": self.recent_success_count,
            "recent_bytes": self.recent_bytes,
            "failure_rate": self.failure_rate,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class _HeadscaleIdentityBinding:
    provider_peer_id: str
    consumer_peer_id: str
    provider_addresses: tuple[str, ...]
    overlay_provider: str = "headscale"


_HEADSCALE_PEER_ID_RE = re.compile(r"[1-9][0-9]{0,18}\Z")
_MAX_HEADSCALE_PEER_ID = (1 << 63) - 1
_PRIMARY_LINK_EVIDENCE_MIN_BYTES = 32 * 1024 * 1024
_PRIMARY_LINK_HARD_FAILURE_REASONS = frozenset(
    {
        "latest_link_probe_failed",
        "packet_loss_high",
    }
)
class TransferService:
    def __init__(
        self,
        request_repo: TransferRequestRepository,
        plan_repo: DownloadPlanRepository,
        report_repo: TransferReportRepository,
        manifest_repo: FileManifestRepository,
        inventory_repo: ProviderInventoryRepository,
        node_repo: NodeRepository,
        reputation_repo: ProviderReputationRepository | None = None,
        strategy_service: StrategyService | None = None,
        chunk_repo: TransferChunkRepository | None = None,
        node_credential_manager: NodeCredentialManager | None = None,
        network_repo: NetworkRepository | None = None,
        manifest_access_authorizer: ManifestAccessAuthorizer | None = None,
        data_plane_status_service: DataPlaneStatusService | None = None,
    ):
        self.request_repo = request_repo
        self.plan_repo = plan_repo
        self.report_repo = report_repo
        self.manifest_repo = manifest_repo
        self.inventory_repo = inventory_repo
        self.node_repo = node_repo
        self.reputation_repo = reputation_repo or ProviderReputationRepository(inventory_repo.session)
        self.strategy_service = strategy_service or StrategyService(TransferStrategyRepository(inventory_repo.session))
        self.chunk_repo = chunk_repo or TransferChunkRepository(request_repo.session)
        self.provider_selector = ProviderSelectionService(node_repo, self.reputation_repo)
        self.data_plane_status_service = (
            data_plane_status_service
            or DataPlaneStatusService(DataPlaneStatusRepository(inventory_repo.session))
        )
        self.node_credential_manager = node_credential_manager or NodeCredentialManager()
        self.network_repo = network_repo or NetworkRepository(inventory_repo.session)
        self.manifest_access_authorizer = (
            manifest_access_authorizer or AuthoritativeManifestAccessService()
        )

    async def _require_manifest_access(
        self,
        manifest: object,
        consumer_id: str,
        *,
        lock_context: bool = False,
    ) -> None:
        authorizer = getattr(self, "manifest_access_authorizer", None)
        if authorizer is None:
            raise TransferAuthorizationError("manifest authorizer is unavailable")
        if lock_context and isinstance(authorizer, AuthoritativeManifestAccessService):
            await authorizer.require_access(manifest, consumer_id, for_update=True)
        else:
            await authorizer.require_access(manifest, consumer_id)

    async def _require_provider_domain_membership(
        self,
        manifest: object,
        provider_id: str,
        *,
        lock_context: bool = False,
    ) -> None:
        authorizer = getattr(self, "manifest_access_authorizer", None)
        membership = getattr(authorizer, "require_domain_membership", None)
        if callable(membership):
            if lock_context and isinstance(authorizer, AuthoritativeManifestAccessService):
                await membership(manifest, provider_id, for_update=True)
            else:
                await membership(manifest, provider_id)
            return
        # Compatibility for deliberately narrow pre-ACL unit doubles. A real
        # TransferService always constructs AuthoritativeManifestAccessService,
        # whose domain gate is mandatory.
        if isinstance(authorizer, AuthoritativeManifestAccessService):
            raise TransferAuthorizationError("provider authorizer is unavailable")

    async def _require_plan_manifest_access(
        self,
        plan: object,
        *,
        lock_context: bool = False,
    ) -> object | None:
        """Re-authorize the manifest backing a persisted plan.

        A plan is a durable capability: after a node's identity, posture, or
        manifest grant is revoked, an old plan must not remain readable or
        mutable through a less frequently used endpoint.  Keep this check in
        the service layer so internal callers and every HTTP route share the
        same fail-closed boundary.

        A few historical unit tests construct ``TransferService`` with
        ``object.__new__`` and only the repository needed for the method under
        test.  Those doubles predate manifest authorization and have neither
        dependency.  Preserve their narrow compatibility while still failing
        closed when either authorization dependency is present but incomplete;
        a production instance is always created by ``__init__`` with both.
        """
        if plan is None:
            raise TransferAuthorizationError("plan authorization context is unavailable")
        manifest_repo = getattr(self, "manifest_repo", None)
        authorizer = getattr(self, "manifest_access_authorizer", None)
        if manifest_repo is None and authorizer is None:
            # Legacy, deliberately minimal test doubles only.  Real service
            # instances can never take this branch.
            return None
        if manifest_repo is None or authorizer is None:
            raise TransferAuthorizationError("manifest authorizer is unavailable")
        getter = getattr(manifest_repo, "get_by_content_hash", None)
        if not callable(getter):
            raise TransferAuthorizationError("manifest repository is unavailable")
        content_hash = str(getattr(plan, "content_hash", "") or "")
        if not content_hash:
            raise TransferAuthorizationError("plan has no content manifest")
        manifest = await getter(content_hash)
        if not manifest:
            raise LookupError(f"File manifest {content_hash} not found")
        await self._require_manifest_access(
            manifest,
            str(getattr(plan, "consumer_id", "") or ""),
            lock_context=lock_context,
        )
        for provider_id in sorted(
            self._providers_from_plan(
                str(getattr(plan, "selected_providers_json", "") or "")
            )
        ):
            await self._require_provider_domain_membership(
                manifest,
                provider_id,
                lock_context=lock_context,
            )
        return manifest

    async def _require_consumer_data_plane(self, consumer_id: str) -> None:
        service = getattr(self, "data_plane_status_service", None)
        if service is None:
            # Compatibility for historical object.__new__ unit doubles.  A
            # production TransferService always constructs this dependency.
            return
        await service.consumer_gate(consumer_id)

    async def _require_plan_data_plane(
        self,
        plan: object,
        *,
        for_update: bool,
    ) -> None:
        service = getattr(self, "data_plane_status_service", None)
        inventory_repo = getattr(self, "inventory_repo", None)
        if service is None and inventory_repo is None:
            return
        if service is None or inventory_repo is None:
            raise DataPlaneStatusError("data_plane_authority_unavailable")

        consumer_id = str(getattr(plan, "consumer_id", "") or "")
        content_hash = str(getattr(plan, "content_hash", "") or "")
        if not consumer_id or not content_hash:
            raise DataPlaneStatusError("plan_data_plane_authority_invalid")
        await service.consumer_gate(consumer_id)

        payloads = sorted(
            self._persisted_provider_payloads(
                str(getattr(plan, "selected_providers_json", "") or "")
            ),
            key=lambda item: str(item.get("provider_id") or ""),
        )
        now = datetime.utcnow()
        # Keep task liveness separate from the underlying provider checks.
        if getattr(plan, "request_id", "").startswith(("dist_seed_", "dist_delivery_")):
            from app.services.distribution_service import task_for_request
            task = await task_for_request(self.request_repo.session, plan.request_id)
            if task.status == "failed" or task.expires_at <= now:
                raise DataPlaneStatusError("distribution_not_executable")
        for payload in payloads:
            provider_id = str(payload.get("provider_id") or "")
            inventory_id = payload.get("inventory_id")
            if not isinstance(inventory_id, str) or not inventory_id:
                raise DataPlaneStatusError("plan_inventory_authority_invalid")
            getter = (
                getattr(inventory_repo, "get_by_inventory_id_for_update", None)
                if for_update
                else getattr(inventory_repo, "get_by_inventory_id", None)
            )
            if not callable(getter):
                raise DataPlaneStatusError("plan_inventory_authority_unavailable")
            inventory = await getter(inventory_id)
            if (
                inventory is None
                or inventory.provider_id != provider_id
                or inventory.content_hash != content_hash
            ):
                raise DataPlaneStatusError("plan_inventory_authority_changed")
            if inventory.status != "available":
                raise DataPlaneStatusError("plan_inventory_unavailable")
            if inventory.expires_at is not None and inventory.expires_at <= now:
                raise DataPlaneStatusError("plan_inventory_expired")
            await service.provider_gate(
                provider_id,
                now=now,
                require_verified=True,
                inventory=inventory,
            )

    def _node_token_for_signing(self, node: NodeORM) -> str:
        try:
            manager = getattr(self, "node_credential_manager", None) or NodeCredentialManager()
            return manager.recover(node)
        except NodeCredentialRecoveryError:
            # During a rolling migration an older in-memory provider adapter
            # may still expose its token. The production ORM has no raw token
            # attribute, so a database dump cannot use this compatibility path.
            legacy = str(getattr(node, "access_token", "") or "")
            if legacy:
                return legacy
            raise RuntimeError(f"Provider {node.node_id} has no recoverable node credential") from None
        except (AttributeError, NodeCredentialError):
            legacy = str(getattr(node, "access_token", "") or "")
            if legacy:
                return legacy
            raise RuntimeError(f"Provider {node.node_id} has no recoverable node credential") from None

    async def create_request(self, payload: TransferRequestCreate, auto_plan: bool = True) -> TransferRequestResponse:
        consumer = await self.node_repo.get_by_node_id(payload.consumer_id)
        if not consumer:
            raise LookupError(f"Consumer node {payload.consumer_id} not found")
        await self._require_consumer_data_plane(payload.consumer_id)
        manifest = await self.manifest_repo.get_by_content_hash(payload.content_hash)
        if not manifest:
            raise LookupError(f"File manifest {payload.content_hash} not found")
        await self._require_manifest_access(manifest, payload.consumer_id)

        if payload.idempotency_key:
            existing = await self.request_repo.get_by_idempotency_key(payload.consumer_id, payload.idempotency_key)
            if existing:
                if (
                    existing.content_hash != payload.content_hash
                    or existing.requested_offset != payload.requested_offset
                    or existing.requested_length != payload.requested_length
                    or getattr(existing, "target_folder", None) != payload.target_folder
                ):
                    raise ValueError("idempotency_key is already used for a different transfer")
                return TransferRequestResponse.model_validate(existing)

        if payload.target_folder and (
            payload.requested_offset != 0
            or payload.requested_length not in (None, int(manifest.size_bytes))
        ):
            raise ValueError("target_folder requires a full-file transfer")

        values = payload.model_dump()
        values["request_id"] = values.get("request_id") or f"req_{uuid.uuid4().hex[:16]}"
        request = await self.request_repo.create(**values)
        if auto_plan:
            try:
                await self.create_download_plan(request.request_id)
                planned = await self.request_repo.get_by_request_id(request.request_id)
                return TransferRequestResponse.model_validate(planned or request)
            except RuntimeError:
                pass
        return TransferRequestResponse.model_validate(request)

    async def create_request_by_search(self, payload: TransferRequestBySearchCreate) -> TransferRequestResponse:
        manifest = await self._select_manifest_for_query(payload.query, require_exact=payload.require_exact)
        if not manifest:
            raise LookupError(f"No file manifest matched query {payload.query!r}")
        return await self.create_request(
            TransferRequestCreate(
                request_id=payload.request_id,
                consumer_id=payload.consumer_id,
                content_hash=manifest.content_hash,
                constraints_json=payload.constraints_json,
                requested_offset=payload.requested_offset,
                requested_length=payload.requested_length,
                priority=payload.priority,
                max_parallelism=payload.max_parallelism,
                idempotency_key=payload.idempotency_key,
            ),
            auto_plan=payload.auto_plan,
        )

    async def _attach_request_file_names(
        self,
        requests: list,
    ) -> list[TransferRequestResponse]:
        responses = [TransferRequestResponse.model_validate(item) for item in requests]
        if not responses:
            return responses
        manifest_repo = getattr(self, "manifest_repo", None)
        loader = getattr(manifest_repo, "get_file_names_by_hashes", None)
        if callable(loader):
            names = await loader({item.content_hash for item in responses if item.content_hash})
            for item in responses:
                item.file_name = names.get(item.content_hash)
        return responses

    async def get_request(self, request_id: str) -> Optional[TransferRequestResponse]:
        request = await self.request_repo.get_by_request_id(request_id)
        if not request:
            return None
        return (await self._attach_request_file_names([request]))[0]

    async def list_requests_for_consumer(self, consumer_id: str, limit: int = 100) -> List[TransferRequestResponse]:
        requests = await self.request_repo.list_for_consumer(consumer_id, limit=limit)
        return await self._attach_request_file_names(requests)

    async def plan_pending_requests(
        self,
        content_hash: Optional[str] = None,
        limit: int = 100,
    ) -> dict:
        requests = (
            await self.request_repo.list_pending_for_content(content_hash, limit=limit)
            if content_hash
            else await self.request_repo.list_pending(limit=limit)
        )
        # Requests stranded in ``planned`` by an expired, never-claimed plan are
        # planned again here; create_download_plan retires the dead plan first.
        list_orphaned = getattr(self.request_repo, "list_orphaned_planned", None)
        if callable(list_orphaned):
            seen = {request.request_id for request in requests}
            for request in await list_orphaned(content_hash, limit=limit):
                if request.request_id not in seen:
                    requests.append(request)
                    seen.add(request.request_id)
        planned: list[str] = []
        skipped: list[dict] = []
        for request in requests:
            try:
                plan = await self.create_download_plan(request.request_id)
                planned.append(plan.plan_id)
            except TransferAuthorizationError as exc:
                skipped.append({"request_id": request.request_id, "reason": str(exc)})
            except DataPlaneStatusError as exc:
                # One offline or stale Consumer must not roll back an unrelated
                # Provider's inventory declaration. Keep the request pending;
                # a later heartbeat/reconciliation pass can plan it.
                skipped.append({"request_id": request.request_id, "reason": exc.code})
            except (RuntimeError, ValueError, LookupError) as exc:
                # One unplannable request (for example a range this Provider
                # cannot serve) must not fail the caller's inventory update.
                skipped.append({"request_id": request.request_id, "reason": str(exc)})
        return {"checked": len(requests), "planned": planned, "skipped": skipped}

    async def create_download_plan(self, request_id: str) -> DownloadPlanResponse:
        # Concurrent inventory declarations for one file each run the planner;
        # the request row lock makes exactly one of them create the plan and
        # lets the others observe it instead of planning a duplicate download.
        request = await self._lock_request(request_id)
        if not request:
            raise LookupError(f"Transfer request {request_id} not found")
        manifest = await self.manifest_repo.get_by_content_hash(request.content_hash)
        if not manifest:
            raise LookupError(f"File manifest {request.content_hash} not found")
        await self._require_manifest_access(manifest, request.consumer_id)
        await self._require_consumer_data_plane(request.consumer_id)
        if request.status not in {"pending", "planned"}:
            raise ValueError(f"Transfer request {request_id} is not plannable")
        now = datetime.utcnow()
        existing_plan = await self._live_plan_for_request(request.request_id, now=now)
        if existing_plan is not None:
            await self._require_plan_data_plane(existing_plan, for_update=False)
            return DownloadPlanResponse.model_validate(existing_plan)
        if request.status == "planned":
            # Every plan expired before a consumer claimed or finished it.
            await self._retire_expired_plans(request.request_id, now=now)
            await self._mark_request_pending(request.request_id)

        return await self._create_download_plan_for_request(request, exclude_provider_ids={request.consumer_id})

    async def _lock_request(self, request_id: str):
        getter = getattr(self.request_repo, "get_by_request_id_for_update", None)
        if callable(getter):
            return await getter(request_id)
        return await self.request_repo.get_by_request_id(request_id)

    async def _live_plan_for_request(self, request_id: str, *, now: datetime):
        finder = getattr(self.plan_repo, "live_plan_for_request", None)
        if callable(finder):
            return await finder(request_id, now=now)
        for plan in await self.plan_repo.list_for_request(request_id, limit=10):
            if plan.status == "paused" or (
                plan.status in {"active", "running"}
                and (plan.expires_at is None or plan.expires_at > now)
            ):
                return plan
        return None

    async def _retire_expired_plans(self, request_id: str, *, now: datetime) -> None:
        retire = getattr(self.plan_repo, "retire_expired_for_request", None)
        if callable(retire):
            await retire(request_id, now=now)

    async def _mark_request_pending(self, request_id: str) -> None:
        marker = getattr(self.request_repo, "mark_pending_unless_completed", None)
        if callable(marker):
            await marker(request_id)
        else:
            await self.request_repo.update_by_request_id(request_id, {"status": "pending"})

    async def _fail_if_retry_budget_exhausted(self, plan_id: str, *, now: datetime) -> None:
        closer = getattr(self.plan_repo, "fail_if_retry_budget_exhausted", None)
        exhausted = await closer(plan_id, now=now) if callable(closer) else None
        if exhausted:
            await self._mark_request_pending(exhausted.request_id)
            raise PlanRetryBudgetExhausted("Download plan retry budget is exhausted")

    async def preview_download_plan(self, request_id: str) -> TransferPlanPreviewResponse:
        request = await self.request_repo.get_by_request_id(request_id)
        if not request:
            raise LookupError(f"Transfer request {request_id} not found")
        manifest = await self.manifest_repo.get_by_content_hash(request.content_hash)
        if not manifest:
            raise LookupError(f"File manifest {request.content_hash} not found")
        await self._require_manifest_access(manifest, request.consumer_id)
        decision = await self._build_transfer_decision(request, exclude_provider_ids={request.consumer_id})
        transfer_plan = decision.plan
        return TransferPlanPreviewResponse(
            request_id=request.request_id,
            content_hash=request.content_hash,
            file_size=decision.manifest.size_bytes,
            requested_offset=transfer_plan.requested_offset,
            requested_length=transfer_plan.requested_length,
            strategy=transfer_plan.strategy,
            provider_ids=[provider.provider_id for provider in transfer_plan.providers],
            chunk_size=transfer_plan.chunk_size,
            chunk_count=len(transfer_plan.chunks),
            parallelism=transfer_plan.parallelism,
            reason=transfer_plan.reason,
            rate_allocation=(
                decision.aggregate_rate_allocation.as_dict()
                if decision.aggregate_rate_allocation is not None
                else {}
            ),
        )

    async def _create_download_plan_for_request(
        self,
        request,
        exclude_provider_ids: Optional[set[str]] = None,
    ) -> DownloadPlanResponse:
        manifest = await self.manifest_repo.get_by_content_hash(request.content_hash)
        if not manifest:
            raise LookupError(f"File manifest {request.content_hash} not found")
        await self._require_manifest_access(manifest, request.consumer_id)
        await self._require_consumer_data_plane(request.consumer_id)
        decision = await self._build_transfer_decision(request, exclude_provider_ids=exclude_provider_ids)
        manifest = decision.manifest
        transfer_plan = decision.plan
        plan_ttl = max(settings.transfer.plan_ttl_seconds, 1)
        expires_at = datetime.utcnow() + timedelta(seconds=plan_ttl)
        plan_id = f"plan_{uuid.uuid4().hex[:16]}"

        provider_payloads = []
        for selected in decision.selected:
            inventory = selected.inventory
            node = selected.node
            rate_allocation = decision.rate_allocations.get(inventory.provider_id)
            primary_evidence = (decision.primary_evidence or {}).get(
                inventory.provider_id
            )
            endpoint_candidates = await self._provider_endpoint_candidates(
                inventory,
                node,
                request.content_hash,
                consumer_id=request.consumer_id,
                trust_domain=str(getattr(manifest, "trust_domain", "default") or "default"),
                rate_allocation=rate_allocation,
            )
            provider_payloads.append(
                {
                    "provider_id": inventory.provider_id,
                    "inventory_id": inventory.inventory_id,
                    "scheduling_role": (
                        "primary"
                        if inventory.provider_id in decision.primary_provider_ids
                        else "fallback"
                    ),
                    "endpoint": endpoint_candidates[0]["url"],
                    "endpoint_candidates": endpoint_candidates,
                    "protocols": self._split_csv(inventory.protocols),
                    "score": round(selected.score, 4),
                    "reason": selected.reason,
                    "score_breakdown": selected.score_breakdown or {},
                    "rate_allocation": (
                        rate_allocation.as_dict() if rate_allocation is not None else {}
                    ),
                    "primary_evidence": (
                        primary_evidence.as_dict()
                        if primary_evidence is not None
                        else {}
                    ),
                    "endpoint_decision": self._endpoint_order_decision(
                        endpoint_candidates,
                        rate_allocation,
                    ),
                }
            )
        chunk_payloads = []
        chunk_values = []
        chunk_attempts = max(getattr(settings.transfer, "chunk_max_attempts", 3), 1)
        for planned_chunk in transfer_plan.chunks:
            chunk_id = f"chunk_{uuid.uuid4().hex[:16]}"
            alternate_json = json.dumps(list(planned_chunk.alternate_provider_ids), ensure_ascii=False)
            chunk_payload = {
                "chunk_id": chunk_id,
                "ordinal": planned_chunk.ordinal,
                "offset": planned_chunk.offset,
                "length": planned_chunk.length,
                "end_offset": planned_chunk.end_offset,
                "provider_id": planned_chunk.provider_id,
                "alternate_provider_ids": list(planned_chunk.alternate_provider_ids),
                "sha256": planned_chunk.sha256,
                "status": "pending",
            }
            chunk_payloads.append(chunk_payload)
            chunk_values.append(
                {
                    "chunk_id": chunk_id,
                    "plan_id": plan_id,
                    "ordinal": planned_chunk.ordinal,
                    "offset": planned_chunk.offset,
                    "length": planned_chunk.length,
                    "sha256": planned_chunk.sha256,
                    "provider_id": planned_chunk.provider_id,
                    "alternate_provider_ids_json": alternate_json,
                    "status": "pending",
                    "bytes_completed": 0,
                    "attempt_count": 0,
                    "max_attempts": chunk_attempts,
                }
            )

        plan = await self.plan_repo.create(
            plan_id=plan_id,
            request_id=request.request_id,
            consumer_id=request.consumer_id,
            content_hash=request.content_hash,
            strategy=transfer_plan.strategy,
            selected_providers_json=json.dumps(provider_payloads, ensure_ascii=False),
            chunks_json=json.dumps(chunk_payloads, ensure_ascii=False),
            # Provider credentials are minted only after the consumer passes
            # the authoritative access gate again while claiming the plan.
            auth_tokens_json="{}",
            reason=transfer_plan.reason,
            total_bytes=manifest.size_bytes,
            requested_offset=transfer_plan.requested_offset,
            requested_length=transfer_plan.requested_length,
            chunk_size=transfer_plan.chunk_size,
            parallelism=transfer_plan.parallelism,
            progress_bytes=0,
            max_attempts=max(getattr(settings.transfer, "plan_max_attempts", 3), 1),
            status="active",
            expires_at=expires_at,
        )
        for values in chunk_values:
            await self.chunk_repo.create(**values)
        await self.request_repo.update_by_request_id(request.request_id, {"status": "planned"})
        response = DownloadPlanResponse.model_validate(plan)
        response.file_name = getattr(manifest, "file_name", None)
        response.target_folder = await self._plan_target_folder(plan)
        return response

    async def _build_transfer_decision(
        self,
        request,
        *,
        exclude_provider_ids: Optional[set[str]] = None,
    ) -> _TransferDecision:
        manifest = await self.manifest_repo.get_by_content_hash(request.content_hash)
        if not manifest:
            raise LookupError(f"File manifest {request.content_hash} not found")

        await self._require_consumer_data_plane(request.consumer_id)

        await self._apply_active_strategy()
        candidates = await self.inventory_repo.list_available_for_content(request.content_hash, limit=500)
        from app.services.distribution_service import task_source
        distribution_source = None
        if getattr(request, "request_id", "").startswith(("dist_seed_", "dist_delivery_")):
            distribution_source = await task_source(self.request_repo.session, request)
        if distribution_source is not None:
            candidates = [item for item in candidates if item.provider_id == distribution_source]
        constraints = self.provider_selector.parse_constraints(request.constraints_json)
        request_priority = int(getattr(request, "priority", 0) or 0)
        scored = await self.provider_selector.score_inventory(
            candidates,
            exclude_provider_ids=exclude_provider_ids or {request.consumer_id},
            constraints=constraints,
            request_priority=request_priority,
        )
        domain_scoped = []
        for item in scored:
            try:
                await self._require_provider_domain_membership(
                    manifest,
                    item.inventory.provider_id,
                )
            except TransferAuthorizationError:
                continue
            domain_scoped.append(item)
        scored = domain_scoped
        if not scored:
            raise RuntimeError("No available provider can serve this content")

        configured_primary_ids = self._ordered_provider_ids(
            getattr(settings.transfer, "primary_provider_ids", "")
        )
        configured_fallback_ids = self._ordered_provider_ids(
            getattr(settings.transfer, "fallback_provider_ids", "")
        )
        # A fallback designation is a safety boundary: those Providers may be
        # persisted as alternates, but must never own an initial chunk.  Do
        # not silently let the primary list win when an ID appears in both
        # tiers; a typo during a regional rollout must fail closed instead of
        # promoting an emergency sender.
        if set(configured_primary_ids) & set(configured_fallback_ids):
            raise RuntimeError(
                "Configured Provider cannot be both primary and fallback"
            )
        require_configured_primary = bool(
            getattr(settings.transfer, "require_configured_primary", False)
        )
        configured_policy = bool(
            configured_primary_ids
            or configured_fallback_ids
            or require_configured_primary
        )
        # Only a persisted distribution stage may choose its own source. Its
        # manifest access, identity, inventory and data-plane gates still apply.
        if distribution_source is not None:
            configured_policy = False
        raw_canary = constraints.get("link_canary")
        if raw_canary is not None and not isinstance(raw_canary, bool):
            raise RuntimeError("link_canary must be a boolean")
        link_canary = raw_canary is True
        requested_bytes = (
            int(request.requested_length)
            if request.requested_length is not None
            else max(int(manifest.size_bytes) - int(request.requested_offset), 0)
        )
        if link_canary:
            if not configured_policy or not configured_primary_ids:
                raise RuntimeError("link_canary requires configured primary Providers")
            if not any(
                constraints.get(key)
                for key in ("target_region", "region", "resource_pool_id")
            ):
                raise RuntimeError(
                    "link_canary requires a target region or resource pool"
                )
            if (
                request.requested_length is None
                or requested_bytes <= 0
                or requested_bytes > _PRIMARY_LINK_EVIDENCE_MIN_BYTES
            ):
                raise RuntimeError("link_canary must request at most 32 MiB")
            if request.max_parallelism != 1:
                raise RuntimeError("link_canary must explicitly use one stream")

        rate_policy_enabled = bool(
            getattr(settings.transfer, "rate_policy_enabled", True)
        )
        rate_policy = (
            self._transfer_rate_policy()
            if rate_policy_enabled or configured_policy
            else None
        )
        candidate_history: dict[
            str, dict[str, tuple[TransferLinkObservation, ...]]
        ] = {}
        candidate_allocations: dict[str, TransferRateAllocation] = {}
        primary_evidence: dict[str, _ProviderPrimaryEvidence] = {}
        planner_candidates = list(scored)
        primary_provider_limit: int | None = None
        if configured_policy:
            if rate_policy is None:  # pragma: no cover - defensive invariant
                raise RuntimeError("Configured primary policy requires link-rate policy")
            evidence_candidates = list(scored)
            if require_configured_primary:
                configured_ids = set(configured_primary_ids) | set(
                    configured_fallback_ids
                )
                evidence_candidates = [
                    item
                    for item in scored
                    if str(item.inventory.provider_id) in configured_ids
                ]
                if not evidence_candidates:
                    raise RuntimeError(
                        "No configured Provider passed the hard eligibility gates"
                    )
            candidate_ids = {
                str(item.inventory.provider_id)
                for item in evidence_candidates
            }
            candidate_history = await self._provider_link_history(
                consumer_id=request.consumer_id,
                provider_ids=candidate_ids,
            )
            candidate_allocations = await self._allocate_provider_link_rates(
                consumer_id=request.consumer_id,
                selected=tuple(evidence_candidates),
                policy=rate_policy,
                history=candidate_history,
            )
            scored, primary_evidence = self._rank_provider_primary_candidates(
                evidence_candidates,
                allocations=candidate_allocations,
                history=candidate_history,
            )
            planner_candidates = await self._configured_primary_candidates(
                scored,
                allocations=candidate_allocations,
                evidence=primary_evidence,
                primary_provider_ids=configured_primary_ids,
                fallback_provider_ids=configured_fallback_ids,
                require_configured_primary=require_configured_primary,
                link_canary=link_canary,
                consumer_id=request.consumer_id,
                trust_domain=str(
                    getattr(manifest, "trust_domain", "default") or "default"
                ),
            )
            primary_provider_limit = 1
        elif link_canary:
            raise RuntimeError("link_canary requires configured primary policy")

        configured_max_providers = int(getattr(settings.transfer, "max_providers", 0) or 0)
        configured_max_parallelism = int(getattr(settings.transfer, "max_parallelism", 0) or 0)
        planner = SizeAwareTransferPlanner(
            direct_max_bytes=max(getattr(settings.transfer, "direct_max_bytes", 8 * 1024 * 1024), 0),
            multi_source_min_bytes=max(
                getattr(settings.transfer, "multi_source_min_bytes", 64 * 1024 * 1024),
                1,
            ),
            min_chunk_bytes=max(getattr(settings.transfer, "min_chunk_bytes", 4 * 1024 * 1024), 1),
            max_chunk_bytes=max(getattr(settings.transfer, "max_chunk_bytes", 32 * 1024 * 1024), 1),
            target_chunk_count=max(getattr(settings.transfer, "target_chunk_count", 32), 1),
            max_providers=min(configured_max_providers or MAX_TRANSFER_STREAMS, MAX_TRANSFER_STREAMS),
            max_parallelism=min(configured_max_parallelism or MAX_TRANSFER_STREAMS, MAX_TRANSFER_STREAMS),
        )
        providers = [
            TransferProvider(
                provider_id=item.inventory.provider_id,
                supports_range="http_range" in self._split_csv(item.inventory.protocols),
            )
            for item in planner_candidates
        ]
        try:
            transfer_plan = planner.plan(
                file_size=manifest.size_bytes,
                providers=providers,
                requested_offset=request.requested_offset,
                requested_length=request.requested_length,
                requested_parallelism=request.max_parallelism,
                manifest_chunk_size=manifest.chunk_size,
                manifest_chunk_hashes=self._manifest_chunk_hashes(manifest.chunk_hashes_json),
                primary_provider_limit=primary_provider_limit,
            )
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        selected_by_id = {
            item.inventory.provider_id: item
            for item in planner_candidates
        }
        selected = tuple(selected_by_id[provider.provider_id] for provider in transfer_plan.providers)
        primary_provider_ids = frozenset(
            str(chunk.provider_id)
            for chunk in transfer_plan.chunks
        )
        if configured_policy:
            configured_winner = str(
                planner_candidates[0].inventory.provider_id
            )
            if primary_provider_ids != frozenset({configured_winner}):
                # A fallback with stronger protocol capabilities must not be
                # silently promoted when the configured winner cannot serve
                # the requested range.
                raise RuntimeError(
                    "Configured primary cannot serve the requested transfer"
                )
        if rate_policy is not None and not candidate_allocations:
            candidate_allocations = await self._allocate_provider_link_rates(
                consumer_id=request.consumer_id,
                selected=selected,
                policy=rate_policy,
            )
        rate_allocations = {
            provider_id: candidate_allocations[provider_id]
            for provider_id in (
                str(item.inventory.provider_id)
                for item in selected
            )
            if provider_id in candidate_allocations
        }
        aggregate_rate_allocation: TransferRateAllocation | None = None
        if rate_policy is not None:
            aggregate_rate_allocation = rate_policy.combine(
                rate_allocations[provider_id]
                for provider_id in sorted(primary_provider_ids)
                if provider_id in rate_allocations
            )
            effective_parallelism = self._effective_rate_parallelism(
                transfer_plan,
                requested_parallelism=request.max_parallelism,
                allocation=aggregate_rate_allocation,
            )
            budget = aggregate_rate_allocation.bandwidth_budget_mbps
            budget_label = f"{budget:.4f}Mbps" if budget is not None else "unobserved"
            rate_reason = (
                "link-rate policy "
                f"transport={aggregate_rate_allocation.preferred_transport}, "
                f"path={aggregate_rate_allocation.path_type}, "
                f"network_path={aggregate_rate_allocation.network_path_type}, "
                f"parallelism={effective_parallelism}/{transfer_plan.parallelism}, "
                f"budget={budget_label}, "
                f"confidence={aggregate_rate_allocation.confidence}"
            )
            transfer_plan = replace(
                transfer_plan,
                parallelism=effective_parallelism,
                reason=f"{transfer_plan.reason}; {rate_reason}",
            )
        return _TransferDecision(
            manifest=manifest,
            plan=transfer_plan,
            selected=selected,
            rate_allocations=rate_allocations,
            primary_provider_ids=primary_provider_ids,
            primary_evidence={
                provider_id: primary_evidence[provider_id]
                for provider_id in rate_allocations
                if provider_id in primary_evidence
            },
            aggregate_rate_allocation=aggregate_rate_allocation,
        )

    @staticmethod
    def _effective_rate_parallelism(
        transfer_plan: object,
        *,
        requested_parallelism: int | None,
        allocation: TransferRateAllocation,
    ) -> int:
        policy_parallelism = max(int(getattr(transfer_plan, "parallelism", 1)), 1)
        chunks = tuple(getattr(transfer_plan, "chunks", ()) or ())
        primary_provider_ids = {
            str(getattr(chunk, "provider_id", "") or "")
            for chunk in chunks
            if str(getattr(chunk, "provider_id", "") or "")
        }
        if not primary_provider_ids:
            primary_provider_ids = {
                str(getattr(provider, "provider_id", "") or "")
                for provider in tuple(
                    getattr(transfer_plan, "providers", ()) or ()
                )
                if str(getattr(provider, "provider_id", "") or "")
            }
        strategy = getattr(transfer_plan, "strategy", "")
        if requested_parallelism is None and (
            strategy == "multi_provider_range"
            or (strategy == "single_provider_range" and len(primary_provider_ids) == 1)
        ):
            # The transport-specific policy is the automatic ramp controller.
            # Explicit request limits remain ceilings; unchunked direct plans
            # remain single-stream by retaining the planner's value.
            policy_parallelism = allocation.parallelism_cap
        return max(
            1,
            min(
                policy_parallelism,
                allocation.parallelism_cap,
                max(len(chunks), 1),
                MAX_TRANSFER_STREAMS,
            ),
        )

    @staticmethod
    def _transfer_rate_policy() -> TransferRatePolicy:
        configured_max_parallelism = int(getattr(settings.transfer, "max_parallelism", 0) or 0)
        configured_max_https = int(
            getattr(settings.transfer, "max_aggregate_https_streams", 16) or 0
        )
        return TransferRatePolicy(
            max_parallelism=configured_max_parallelism if configured_max_parallelism > 0 else None,
            max_aggregate_https_streams=configured_max_https if configured_max_https > 0 else None,
            https_cold_start_parallelism=settings.transfer.https_cold_start_parallelism,
            bandwidth_headroom_ratio=float(
                getattr(settings.transfer, "link_bandwidth_headroom_ratio", 0.85)
            ),
            failure_rate_threshold=float(
                getattr(settings.transfer, "link_failure_rate_threshold", 0.25)
            ),
            min_parallel_samples=max(
                int(getattr(settings.transfer, "link_min_parallel_samples", 2)),
                1,
            ),
        )

    async def _allocate_provider_link_rates(
        self,
        *,
        consumer_id: str,
        selected: tuple[object, ...],
        policy: TransferRatePolicy,
        history: dict[
            str, dict[str, tuple[TransferLinkObservation, ...]]
        ] | None = None,
    ) -> dict[str, TransferRateAllocation]:
        provider_ids = {
            str(item.inventory.provider_id)
            for item in selected
        }
        if history is None:
            history = await self._provider_link_history(
                consumer_id=consumer_id,
                provider_ids=provider_ids,
            )
        allocations: dict[str, TransferRateAllocation] = {}
        for item in selected:
            provider_id = str(item.inventory.provider_id)
            snapshot = await self._consumer_link_snapshot(
                consumer_id=consumer_id,
                provider_id=provider_id,
            )
            declared_bandwidth = self._provider_declared_bandwidth(
                item.node,
                item.inventory,
            )
            provider_history = history.get(provider_id, {})
            localapi_allocation = policy.allocate(
                provider_id,
                snapshot=snapshot,
                observations=provider_history.get("tailscale_localapi", ()),
                declared_bandwidth_mbps=declared_bandwidth,
                transport_mode="tailscale_localapi",
            )
            has_https = self._inventory_has_safe_https_candidate(item.inventory)
            localapi_circuit_open = self._rate_allocation_circuit_open(
                localapi_allocation
            )
            prefer_https = has_https and (
                localapi_allocation.network_path_type in {"relay", "unknown"}
                or localapi_circuit_open
            )
            if prefer_https:
                https_allocation = policy.allocate(
                    provider_id,
                    snapshot=snapshot,
                    observations=provider_history.get("https", ()),
                    declared_bandwidth_mbps=declared_bandwidth,
                    transport_mode="https",
                )
                https_circuit_open = self._rate_allocation_circuit_open(
                    https_allocation
                )
                if https_circuit_open:
                    https_history = provider_history.get("https", ())
                    if self._https_half_open_due(https_history):
                        allocation = replace(
                            https_allocation,
                            parallelism_cap=1,
                            reasons=https_allocation.reasons
                            + (
                                "safe_https_candidate_available",
                                "https_circuit_open",
                                "https_timed_half_open_single_stream",
                            ),
                        )
                    else:
                        allocation = replace(
                            localapi_allocation,
                            parallelism_cap=1,
                            reasons=localapi_allocation.reasons
                            + (
                                "safe_https_candidate_available",
                                "https_circuit_open",
                                "https_circuit_open_localapi_fallback",
                            ),
                        )
                else:
                    selection_reason = (
                        "https_selected_for_localapi_circuit"
                        if localapi_circuit_open
                        else f"https_selected_for_overlay_{localapi_allocation.network_path_type}"
                    )
                    allocation = replace(
                        https_allocation,
                        reasons=https_allocation.reasons
                        + ("safe_https_candidate_available", selection_reason),
                    )
            else:
                if not has_https:
                    selection_reason = "safe_https_candidate_unavailable"
                elif localapi_allocation.network_path_type in {"direct", "lan"}:
                    selection_reason = (
                        f"localapi_selected_for_healthy_{localapi_allocation.network_path_type}"
                    )
                else:
                    selection_reason = "localapi_selected_by_link_policy"
                allocation = replace(
                    localapi_allocation,
                    reasons=localapi_allocation.reasons + (selection_reason,),
                )
            allocations[provider_id] = allocation
        return allocations

    @staticmethod
    def _provider_declared_bandwidth(node: object, inventory: object) -> float | None:
        """Return a scheduling ceiling without converting zero into capacity.

        A managed Agent currently uses zero for an unavailable live bandwidth
        reading.  When that explicit value is present, a nominal inventory
        declaration must not be substituted and presented as current free
        capacity.  The declaration remains usable only when the node omitted
        the live field entirely.
        """
        node_value = getattr(node, "free_bandwidth_mbps", None)
        if node_value is not None:
            numeric = float(node_value)
            return numeric if numeric > 0 else None
        inventory_value = getattr(inventory, "max_bandwidth_mbps", None)
        if inventory_value is None:
            return None
        numeric = float(inventory_value)
        return numeric if numeric > 0 else None

    @staticmethod
    def _ordered_provider_ids(raw: object) -> tuple[str, ...]:
        if isinstance(raw, str):
            values = raw.split(",")
        elif isinstance(raw, (tuple, list)):
            values = raw
        else:
            values = ()
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            provider_id = str(value).strip()
            if provider_id and provider_id not in seen:
                seen.add(provider_id)
                result.append(provider_id)
        return tuple(result)

    async def _configured_primary_candidates(
        self,
        scored: list[object],
        *,
        allocations: dict[str, TransferRateAllocation],
        evidence: dict[str, _ProviderPrimaryEvidence],
        primary_provider_ids: tuple[str, ...],
        fallback_provider_ids: tuple[str, ...],
        require_configured_primary: bool,
        link_canary: bool,
        consumer_id: str,
        trust_domain: str,
    ) -> list[object]:
        """Resolve one configured primary and ordered fallback-only Providers."""
        by_id = {
            str(item.inventory.provider_id): item
            for item in scored
        }
        configured_primary = [
            by_id[provider_id]
            for provider_id in primary_provider_ids
            if provider_id in by_id
        ]

        if link_canary:
            if len(configured_primary) != 1:
                raise RuntimeError(
                    "link_canary constraints must resolve one configured primary Provider"
                )
            candidate = configured_primary[0]
            provider_id = str(candidate.inventory.provider_id)
            allocation = allocations.get(provider_id)
            probe_snapshot = await self._consumer_link_snapshot(
                consumer_id=consumer_id,
                provider_id=provider_id,
            )
            probe_loss = probe_snapshot.packet_loss_pct
            if (
                allocation is None
                or probe_snapshot.direction != "consumer_to_provider"
                or not probe_snapshot.successful
                or (probe_loss is not None and float(probe_loss) >= 2)
            ):
                raise RuntimeError(
                    "link_canary requires a fresh healthy Consumer link probe"
                )
            try:
                await self._headscale_identity_binding(
                    provider_id=provider_id,
                    consumer_id=consumer_id,
                    trust_domain=trust_domain,
                    now=datetime.utcnow(),
                    for_update=False,
                )
            except TransferAuthorizationError as exc:
                raise RuntimeError(
                    "link_canary requires bound Provider and Consumer identities"
                ) from exc
            # A canary is deliberately one Provider with no runtime fallback;
            # it may establish the first goodput sample but no larger plan may
            # use that bypass.
            return [candidate]

        measured_primary = [
            candidate
            for candidate in configured_primary
            if evidence.get(str(candidate.inventory.provider_id)) is not None
            and evidence[str(candidate.inventory.provider_id)].measured_healthy
        ]
        if measured_primary:
            chosen = measured_primary[0]
            remaining_primary = measured_primary[1:]
        else:
            if require_configured_primary:
                raise RuntimeError(
                    "No configured primary has fresh healthy transport throughput evidence"
                )
            fallback_set = set(fallback_provider_ids)
            generic = [
                candidate
                for candidate in scored
                if str(candidate.inventory.provider_id) not in fallback_set
            ]
            if not generic:
                raise RuntimeError("No non-fallback Provider can serve this content")
            chosen = generic[0]
            remaining_primary = [
                candidate
                for candidate in generic[1:]
                if evidence.get(str(candidate.inventory.provider_id)) is not None
                and evidence[str(candidate.inventory.provider_id)].measured_healthy
            ]

        chosen_id = str(chosen.inventory.provider_id)
        ordered_fallback = [
            by_id[provider_id]
            for provider_id in fallback_provider_ids
            if provider_id in by_id and provider_id != chosen_id
        ]
        result = [chosen, *remaining_primary, *ordered_fallback]
        deduplicated: list[object] = []
        seen: set[str] = set()
        for candidate in result:
            provider_id = str(candidate.inventory.provider_id)
            if provider_id not in seen:
                seen.add(provider_id)
                deduplicated.append(candidate)
        return deduplicated

    @classmethod
    def _rank_provider_primary_candidates(
        cls,
        scored: list[object],
        *,
        allocations: dict[str, TransferRateAllocation],
        history: dict[str, dict[str, tuple[TransferLinkObservation, ...]]],
        now: datetime | None = None,
    ) -> tuple[list[object], dict[str, _ProviderPrimaryEvidence]]:
        """Rank hard-gated Providers using fresh Consumer-side evidence.

        The static scorer remains useful for cold-start ordering, but its
        manual-priority component must not promote an unmeasured link.  A
        manual preference is therefore applied only inside the
        ``measured_healthy`` tier, after an authenticated Provider has already
        passed the caller's lifecycle, inventory, and data-plane gates.
        """
        current = now or datetime.utcnow()
        if current.tzinfo is not None:
            current = current.astimezone(timezone.utc).replace(tzinfo=None)
        evidence_by_provider: dict[str, _ProviderPrimaryEvidence] = {}
        for item in scored:
            provider_id = str(item.inventory.provider_id)
            allocation = allocations.get(provider_id)
            if allocation is None:
                evidence = _ProviderPrimaryEvidence(
                    provider_id=provider_id,
                    tier="unmeasured",
                    measured_healthy=False,
                    transport="unobserved",
                    throughput_mbps=None,
                    recent_sample_count=0,
                    recent_success_count=0,
                    recent_bytes=0,
                    failure_rate=None,
                    reasons=("rate_allocation_missing",),
                )
            else:
                observations = history.get(provider_id, {}).get(
                    allocation.preferred_transport,
                    (),
                )
                evidence = cls._provider_primary_evidence(
                    provider_id,
                    allocation=allocation,
                    observations=observations,
                    now=current,
                )
            evidence_by_provider[provider_id] = evidence

        tier_order = {
            "measured_healthy": 3,
            "path_observed": 2,
            "unmeasured": 1,
            "unhealthy": 0,
        }

        def rank_key(item: object) -> tuple[float, float, float, float, str]:
            provider_id = str(item.inventory.provider_id)
            evidence = evidence_by_provider[provider_id]
            manual_priority = (
                min(max(float(getattr(item.node, "priority", 0) or 0), 0.0), 100.0)
                if evidence.measured_healthy
                else 0.0
            )
            throughput = (
                float(evidence.throughput_mbps)
                if evidence.throughput_mbps is not None
                else 0.0
            )
            static_score = cls._score_without_manual_priority(item)
            return (
                -float(tier_order[evidence.tier]),
                -manual_priority,
                -throughput,
                -static_score,
                provider_id,
            )

        return sorted(scored, key=rank_key), evidence_by_provider

    @classmethod
    def _provider_primary_evidence(
        cls,
        provider_id: str,
        *,
        allocation: TransferRateAllocation,
        observations: tuple[TransferLinkObservation, ...],
        now: datetime,
    ) -> _ProviderPrimaryEvidence:
        max_age_seconds = max(
            int(
                getattr(
                    settings.transfer,
                    "link_observation_max_age_seconds",
                    900,
                )
            ),
            1,
        )
        recent = tuple(
            item
            for item in observations
            if cls._fresh_link_observation(
                item,
                now=now,
                max_age_seconds=max_age_seconds,
            )
        )
        successful_samples = tuple(
            item
            for item in recent
            if (
                item.success
                and item.avg_mbps is not None
                and float(item.avg_mbps) > 0
                and item.bytes_transferred > 0
                and (
                    item.duration_ms is None
                    or item.duration_ms >= 1000
                    or item.bytes_transferred >= _PRIMARY_LINK_EVIDENCE_MIN_BYTES
                )
            )
        )
        recent_bytes = sum(item.bytes_transferred for item in successful_samples)
        failure_rate = (
            sum(not item.success for item in recent) / len(recent)
            if recent
            else None
        )
        threshold = float(
            getattr(settings.transfer, "link_failure_rate_threshold", 0.25)
        )
        hard_failures = tuple(
            reason
            for reason in allocation.reasons
            if reason in _PRIMARY_LINK_HARD_FAILURE_REASONS
        )
        measured = (
            bool(successful_samples)
            and recent_bytes >= _PRIMARY_LINK_EVIDENCE_MIN_BYTES
        )
        healthy = (
            measured
            and not hard_failures
            and (failure_rate is None or failure_rate < threshold)
        )
        path_observed = allocation.telemetry_direction == "consumer_to_provider"
        if healthy:
            tier = "measured_healthy"
        elif hard_failures or (
            recent and failure_rate is not None and failure_rate >= threshold
        ):
            tier = "unhealthy"
        elif path_observed or recent:
            tier = "path_observed"
        else:
            tier = "unmeasured"

        reasons: list[str] = []
        if healthy:
            reasons.append("fresh_transport_goodput_measured")
        elif not measured:
            reasons.append("fresh_transport_goodput_insufficient")
        if not path_observed:
            reasons.append("fresh_path_snapshot_unobserved")
        if hard_failures:
            reasons.extend(hard_failures)
        if failure_rate is not None and failure_rate >= threshold:
            reasons.append("fresh_transport_failure_rate_high")

        return _ProviderPrimaryEvidence(
            provider_id=provider_id,
            tier=tier,
            measured_healthy=healthy,
            transport=allocation.preferred_transport,
            throughput_mbps=cls._weighted_recent_goodput(successful_samples),
            recent_sample_count=len(recent),
            recent_success_count=len(successful_samples),
            recent_bytes=recent_bytes,
            failure_rate=(
                round(failure_rate, 4) if failure_rate is not None else None
            ),
            reasons=tuple(dict.fromkeys(reasons)),
        )

    @staticmethod
    def _fresh_link_observation(
        observation: TransferLinkObservation,
        *,
        now: datetime,
        max_age_seconds: int,
    ) -> bool:
        observed_at = observation.observed_at
        if not isinstance(observed_at, datetime):
            return False
        if observed_at.tzinfo is not None:
            observed_at = observed_at.astimezone(timezone.utc).replace(tzinfo=None)
        age_seconds = (now - observed_at).total_seconds()
        return -120 <= age_seconds <= max_age_seconds

    @staticmethod
    def _weighted_recent_goodput(
        observations: tuple[TransferLinkObservation, ...],
    ) -> float | None:
        samples = sorted(
            (
                float(item.avg_mbps),
                int(item.bytes_transferred),
            )
            for item in observations
            if item.avg_mbps is not None and item.bytes_transferred > 0
        )
        if not samples:
            return None
        midpoint = sum(weight for _rate, weight in samples) / 2
        cumulative = 0
        for rate, weight in samples:
            cumulative += weight
            if cumulative >= midpoint:
                return round(rate, 4)
        return round(samples[-1][0], 4)

    @staticmethod
    def _score_without_manual_priority(item: object) -> float:
        score = float(getattr(item, "score", 0.0) or 0.0)
        breakdown = getattr(item, "score_breakdown", None)
        if not isinstance(breakdown, dict):
            return score
        components = breakdown.get("components")
        if not isinstance(components, dict):
            return score
        priority = components.get("priority")
        if not isinstance(priority, dict):
            return score
        contribution = priority.get("contribution")
        try:
            return score - float(contribution or 0.0)
        except (TypeError, ValueError):
            return score

    @staticmethod
    def _rate_allocation_circuit_open(
        allocation: TransferRateAllocation,
    ) -> bool:
        return bool(
            set(allocation.reasons)
            & {
                "parallel_failure_rate_high",
                "overall_failure_rate_high",
                "latest_link_probe_failed",
                "packet_loss_high",
                "jitter_high",
                "rtt_very_high",
            }
        )

    @staticmethod
    def _https_half_open_due(
        observations: tuple[TransferLinkObservation, ...],
        *,
        now: datetime | None = None,
    ) -> bool:
        latest_failure = max(
            (
                item.observed_at
                for item in observations
                if not item.success and isinstance(item.observed_at, datetime)
            ),
            default=None,
        )
        if latest_failure is None:
            return False
        if latest_failure.tzinfo is not None:
            latest_failure = latest_failure.astimezone(timezone.utc).replace(tzinfo=None)
        current = now or datetime.utcnow()
        if current.tzinfo is not None:
            current = current.astimezone(timezone.utc).replace(tzinfo=None)
        half_open_seconds = max(
            int(
                getattr(
                    settings.transfer,
                    "link_transport_half_open_seconds",
                    900,
                )
            ),
            60,
        )
        return current >= latest_failure + timedelta(seconds=half_open_seconds)

    async def _provider_link_history(
        self,
        *,
        consumer_id: str,
        provider_ids: set[str],
    ) -> dict[str, dict[str, tuple[TransferLinkObservation, ...]]]:
        result: dict[str, dict[str, list[TransferLinkObservation]]] = {
            provider_id: {} for provider_id in provider_ids
        }
        loader = getattr(self.report_repo, "list_for_consumer_with_plans", None)
        if not callable(loader) or not provider_ids:
            return {provider_id: {} for provider_id in provider_ids}
        since = datetime.utcnow() - timedelta(
            days=max(int(getattr(settings.transfer, "link_history_days", 30)), 1)
        )
        rows = await loader(
            consumer_id,
            since=since,
            limit=max(
                int(getattr(settings.transfer, "link_history_report_limit", 500)),
                1,
            ),
        )
        seen_plans: set[str] = set()
        for report, plan in rows:
            plan_id = str(getattr(plan, "plan_id", "") or "")
            if not plan_id or plan_id in seen_plans:
                continue
            seen_plans.add(plan_id)
            plan_provider_ids = self._providers_from_plan(
                getattr(plan, "selected_providers_json", None)
            )
            relevant_candidates = plan_provider_ids & provider_ids
            if not relevant_candidates:
                continue
            metadata = self._metadata_object(
                getattr(report, "metadata_json", None)
            )
            outcomes = self._report_transport_outcomes(
                metadata,
                plan_provider_ids=plan_provider_ids,
                relevant_provider_ids=relevant_candidates,
                report_success=bool(getattr(report, "success", False)),
                candidate_transports=self._persisted_candidate_transports(
                    getattr(plan, "selected_providers_json", None)
                ),
            )
            if not outcomes:
                continue
            # Persisted fallback-only Providers are capability candidates, not
            # active scheduler lanes.  Divide concurrency only across links
            # that the verified report actually attributes.
            provider_count = max(
                len({provider_id for provider_id, _transport in outcomes}),
                1,
            )
            plan_parallelism = max(int(getattr(plan, "parallelism", 1) or 1), 1)
            per_provider_parallelism = max(
                1,
                (plan_parallelism + provider_count - 1) // provider_count,
            )
            successful_provider_count = max(
                len(
                    {
                        provider_id
                        for (provider_id, _transport), success in outcomes.items()
                        if success
                    }
                ),
                1,
            )
            report_mbps = getattr(report, "avg_mbps", None)
            per_provider_mbps = (
                float(report_mbps) / successful_provider_count
                if report_mbps is not None and float(report_mbps) >= 0
                else None
            )
            per_provider_bytes = max(
                int(getattr(report, "bytes_transferred", 0) or 0)
                // successful_provider_count,
                0,
            )
            scheduler_meta = metadata.get("scheduler")
            measured_rates = (
                scheduler_meta.get("provider_rates_mbps")
                if isinstance(scheduler_meta, dict)
                and isinstance(scheduler_meta.get("provider_rates_mbps"), dict)
                else {}
            )
            for (provider_id, transport_mode), success in outcomes.items():
                explicit_rate = measured_rates.get(provider_id)
                observed_mbps: Optional[float] = None
                if success:
                    if (
                        isinstance(explicit_rate, (int, float))
                        and not isinstance(explicit_rate, bool)
                        and explicit_rate > 0
                    ):
                        observed_mbps = float(explicit_rate)
                    else:
                        observed_mbps = per_provider_mbps
                result[provider_id].setdefault(transport_mode, []).append(
                    TransferLinkObservation(
                        success=success,
                        parallelism=per_provider_parallelism,
                        avg_mbps=observed_mbps,
                        bytes_transferred=per_provider_bytes if success else 0,
                        duration_ms=getattr(report, "duration_ms", None),
                        observed_at=getattr(report, "created_at", None),
                    )
                )
        return {
            provider_id: {
                transport_mode: tuple(observations)
                for transport_mode, observations in transport_history.items()
            }
            for provider_id, transport_history in result.items()
        }

    @classmethod
    def _report_transport_outcomes(
        cls,
        metadata: dict,
        *,
        plan_provider_ids: set[str],
        relevant_provider_ids: set[str],
        report_success: bool,
        candidate_transports: dict[str, tuple[str, ...]],
    ) -> dict[tuple[str, str], bool]:
        """Attribute one report only through observed endpoint transport evidence."""
        outcomes: dict[tuple[str, str], bool] = {}
        singleton_provider = (
            next(iter(plan_provider_ids)) if len(plan_provider_ids) == 1 else None
        )
        failovers = metadata.get("endpoint_failovers")
        if isinstance(failovers, list):
            for evidence in failovers:
                if not isinstance(evidence, dict):
                    continue
                provider_id = evidence.get("provider_id") or singleton_provider
                if provider_id not in relevant_provider_ids:
                    continue
                transport_mode = cls._evidence_candidate_transport(
                    evidence,
                    provider_id=str(provider_id),
                    candidate_transports=candidate_transports,
                )
                outcomes[(str(provider_id), transport_mode)] = False

        if report_success:
            providers_used = metadata.get("providers_used")
            if (
                not isinstance(providers_used, dict)
                or not providers_used
                or any(not isinstance(provider_id, str) for provider_id in providers_used.values())
            ):
                return outcomes
            used_provider_ids = set(providers_used.values())
            endpoints_used = metadata.get("endpoints_used")
            if (
                not isinstance(endpoints_used, dict)
                or set(endpoints_used) != set(providers_used)
                or metadata.get("chunk_count") != len(providers_used)
            ):
                return outcomes

            if len(used_provider_ids) == 1:
                success_provider = next(iter(used_provider_ids))
                if (
                    success_provider not in plan_provider_ids
                    or success_provider not in relevant_provider_ids
                ):
                    return outcomes
                used_indexes: set[int] = set()
                used_transports: set[str] = set()
                for chunk_id in providers_used:
                    evidence = endpoints_used.get(chunk_id)
                    if not isinstance(evidence, dict):
                        return outcomes
                    evidence_provider = evidence.get("provider_id")
                    if evidence_provider not in {None, success_provider}:
                        return outcomes
                    candidate_index = evidence.get("candidate_index")
                    if not isinstance(candidate_index, int) or isinstance(candidate_index, bool):
                        return outcomes
                    transport_mode = cls._evidence_candidate_transport(
                        evidence,
                        provider_id=success_provider,
                        candidate_transports=candidate_transports,
                    )
                    if transport_mode == "unknown":
                        return outcomes
                    used_indexes.add(candidate_index)
                    used_transports.add(transport_mode)
                # No mixed candidates or transports may promote a concurrency tier.
                if len(used_indexes) != 1 or len(used_transports) != 1:
                    return outcomes
                transport_mode = next(iter(used_transports))
                if outcomes.get((success_provider, transport_mode)) is False:
                    return outcomes
                outcomes[(success_provider, transport_mode)] = True
                return outcomes

            # Multi-provider completions attribute per-provider outcomes only when
            # the consumer reports explicit per-provider measured rates so fast
            # nodes never mask slow nodes.
            scheduler_meta = metadata.get("scheduler")
            measured_rates = (
                scheduler_meta.get("provider_rates_mbps")
                if isinstance(scheduler_meta, dict)
                and isinstance(scheduler_meta.get("provider_rates_mbps"), dict)
                else None
            )
            if not measured_rates:
                return outcomes
            per_provider_indexes: dict[str, set[int]] = {}
            per_provider_transports: dict[str, set[str]] = {}
            for chunk_id, provider_id in providers_used.items():
                if provider_id not in plan_provider_ids:
                    return outcomes
                evidence = endpoints_used.get(chunk_id)
                if not isinstance(evidence, dict):
                    return outcomes
                evidence_provider = evidence.get("provider_id")
                if evidence_provider not in {None, provider_id}:
                    return outcomes
                candidate_index = evidence.get("candidate_index")
                if not isinstance(candidate_index, int) or isinstance(candidate_index, bool):
                    return outcomes
                transport_mode = cls._evidence_candidate_transport(
                    evidence,
                    provider_id=provider_id,
                    candidate_transports=candidate_transports,
                )
                if transport_mode == "unknown":
                    return outcomes
                per_provider_indexes.setdefault(provider_id, set()).add(candidate_index)
                per_provider_transports.setdefault(provider_id, set()).add(transport_mode)
            for provider_id in used_provider_ids:
                if provider_id not in relevant_provider_ids:
                    continue
                rate = measured_rates.get(provider_id)
                if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:
                    continue
                if len(per_provider_indexes.get(provider_id, set())) != 1:
                    continue
                transports = per_provider_transports.get(provider_id, set())
                if len(transports) != 1:
                    continue
                transport_mode = next(iter(transports))
                if outcomes.get((provider_id, transport_mode)) is False:
                    continue
                outcomes[(provider_id, transport_mode)] = True
            return outcomes

        providers_failed = metadata.get("providers_failed")
        if isinstance(providers_failed, list):
            for provider_id in providers_failed:
                if not isinstance(provider_id, str) or provider_id not in relevant_provider_ids:
                    continue
                if not any(key[0] == provider_id for key in outcomes):
                    outcomes[(provider_id, "unknown")] = False
        return outcomes

    @classmethod
    def _evidence_candidate_transport(
        cls,
        evidence: dict,
        *,
        provider_id: str,
        candidate_transports: dict[str, tuple[str, ...]],
    ) -> str:
        candidate_index = evidence.get("candidate_index")
        candidates = candidate_transports.get(provider_id, ())
        if (
            not isinstance(candidate_index, int)
            or isinstance(candidate_index, bool)
            or candidate_index < 0
            or candidate_index >= len(candidates)
        ):
            return "unknown"
        return candidates[candidate_index]

    @classmethod
    def _persisted_candidate_transports(
        cls,
        raw: str | None,
    ) -> dict[str, tuple[str, ...]]:
        try:
            providers = json.loads(raw or "[]")
        except (TypeError, json.JSONDecodeError):
            return {}
        if not isinstance(providers, list):
            return {}
        result: dict[str, tuple[str, ...]] = {}
        for provider in providers:
            if not isinstance(provider, dict):
                continue
            provider_id = provider.get("provider_id")
            candidates = provider.get("endpoint_candidates")
            if (
                not isinstance(provider_id, str)
                or provider_id in result
                or not isinstance(candidates, list)
                or len(candidates) > 8
            ):
                continue
            result[provider_id] = tuple(
                cls._persisted_candidate_transport(candidate)
                for candidate in candidates
            )
        return result

    @classmethod
    def _persisted_candidate_transport(cls, candidate: object) -> str:
        if isinstance(candidate, str):
            url = candidate.strip()
            contract: dict = {}
        elif isinstance(candidate, dict):
            url = str(candidate.get("url") or candidate.get("endpoint") or "").strip()
            contract = candidate
        else:
            return "unknown"
        parsed = urlsplit(url)
        if (
            parsed.scheme == "https"
            and cls._safe_provider_endpoint(url, allow_loopback=False)
        ):
            return "https"
        hostname = parsed.hostname or ""
        if (
            isinstance(candidate, dict)
            and parsed.scheme == "http"
            and is_overlay_address(hostname)
            and contract.get("transport_mode") == "tailscale_localapi"
            and contract.get("transport_security") == "wireguard"
            and contract.get("expected_address") == hostname
        ):
            return "tailscale_localapi"
        return "unknown"

    async def _consumer_link_snapshot(
        self,
        *,
        consumer_id: str,
        provider_id: str,
    ) -> TransferLinkSnapshot:
        # Only the Consumer's observation controls endpoint ordering. Provider
        # metadata and reverse-direction self-reports cannot assert directness.
        loader = getattr(self.network_repo, "link_for_pair", None)
        if not callable(loader):
            return TransferLinkSnapshot()
        link = await loader(consumer_id, provider_id)
        if link is None:
            return TransferLinkSnapshot()
        observed_at = getattr(link, "observed_at", None)
        max_age = max(
            int(getattr(settings.transfer, "link_observation_max_age_seconds", 900)),
            1,
        )
        if not isinstance(observed_at, datetime):
            return TransferLinkSnapshot()
        if observed_at.tzinfo is not None:
            observed_at = observed_at.astimezone(timezone.utc).replace(tzinfo=None)
        age_seconds = (datetime.utcnow() - observed_at).total_seconds()
        if age_seconds < -120 or age_seconds > max_age:
            return TransferLinkSnapshot()
        return TransferLinkSnapshot(
            path_type=str(getattr(link, "path_type", "unknown") or "unknown"),
            rtt_ms=getattr(link, "rtt_ms", None),
            jitter_ms=getattr(link, "jitter_ms", None),
            packet_loss_pct=getattr(link, "packet_loss_pct", None),
            throughput_mbps=getattr(link, "throughput_mbps", None),
            successful=bool(getattr(link, "successful", False)),
            direction="consumer_to_provider",
        )

    @staticmethod
    def _metadata_object(raw: str | None) -> dict:
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    async def get_plan(self, plan_id: str) -> Optional[DownloadPlanResponse]:
        plan = await self.plan_repo.get_by_plan_id(plan_id)
        if not plan:
            return None
        manifest = await self._require_plan_manifest_access(plan)
        await self._require_plan_data_plane(plan, for_update=False)
        response = DownloadPlanResponse.model_validate(plan)
        response.file_name = getattr(manifest, "file_name", None)
        response.target_folder = await self._plan_target_folder(plan)
        return response

    async def get_plan_for_admin(self, plan_id: str) -> Optional[DownloadPlanResponse]:
        """Return control-plane state without exposing worker capabilities.

        Administrators still pass the durable manifest policy, but an offline
        consumer does not make its control-plane record unreadable.  Provider
        bearer tokens are deliberately removed on the server before FastAPI
        serializes the response.
        """
        plan = await self.plan_repo.get_by_plan_id(plan_id)
        if not plan:
            return None
        await self._require_plan_manifest_access(plan)
        return self._overview_plan_response(plan)

    async def list_chunks_for_plan(self, plan_id: str) -> List[TransferChunkResponse]:
        plan = await self.plan_repo.get_by_plan_id(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        await self._require_plan_manifest_access(plan)
        await self._require_plan_data_plane(plan, for_update=False)
        chunks = await self.chunk_repo.list_for_plan(plan_id)
        return [TransferChunkResponse.model_validate(chunk) for chunk in chunks]

    async def list_chunks_for_admin(self, plan_id: str) -> List[TransferChunkResponse]:
        """List control-plane chunk state without invoking the worker path."""
        plan = await self.plan_repo.get_by_plan_id(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        await self._require_plan_manifest_access(plan)
        chunks = await self.chunk_repo.list_for_plan(plan_id)
        return [TransferChunkResponse.model_validate(chunk) for chunk in chunks]

    async def claim_plan(
        self,
        plan_id: str,
        *,
        worker_id: str,
        lease_seconds: int | None = None,
    ) -> DownloadPlanResponse:
        # Hold the durable plan row while the consumer/provider identities,
        # ACL, trust-domain and posture context are re-read under their own row
        # locks.  This prevents a claim from minting credentials from an old
        # pre-revocation snapshot.
        locking_getter = getattr(self.plan_repo, "get_by_plan_id_for_update", None)
        plan = (
            await locking_getter(plan_id)
            if callable(locking_getter)
            else await self.plan_repo.get_by_plan_id(plan_id)
        )
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        now = datetime.utcnow()
        manifest = await self._require_plan_manifest_access(plan, lock_context=True)
        await self._require_plan_data_plane(plan, for_update=True)
        if plan.expires_at and plan.expires_at <= now:
            raise ValueError("Download plan has expired")
        if plan.status in {"paused", "completed", "failed", "cancelled", "expired"}:
            raise ValueError(f"Download plan is {plan.status}")
        # Close an unleased plan that has used its attempts before minting
        # credentials.  The route commits this before answering 409, so the
        # plan does not stay claimable forever.
        await self._fail_if_retry_budget_exhausted(plan_id, now=now)
        duration = lease_seconds or getattr(settings.transfer, "lease_seconds", 60)
        duration = min(max(duration, 15), 900)
        validity_seconds = max(getattr(settings.transfer, "plan_ttl_seconds", 300), duration, 1)
        refreshed_expires_at = now + timedelta(seconds=validity_seconds)
        if plan.expires_at and plan.expires_at > refreshed_expires_at:
            refreshed_expires_at = plan.expires_at
        # A plan may remain valid for several minutes, but a bearer capability
        # must stop working within the 60-second revoke contract.  Renewal
        # rotates it without extending the plan itself.
        token_ttl_seconds = min(
            max(int(getattr(settings.transfer, "token_ttl_seconds", 60)), 15),
            60,
        )
        token_expires_at = min(
            refreshed_expires_at,
            now + timedelta(seconds=token_ttl_seconds),
        )
        trust_domain = str(
            getattr(manifest, "trust_domain", "default") or "default"
        )
        auth_tokens_json = await self._refreshed_auth_tokens(
            plan,
            token_expires_at,
            trust_domain=trust_domain,
            lock_context=True,
        )
        claimed = await self.plan_repo.claim(
            plan_id,
            worker_id=worker_id,
            now=now,
            lease_expires_at=now + timedelta(seconds=duration),
            plan_expires_at=refreshed_expires_at,
            auth_tokens_json=auth_tokens_json,
        )
        if not claimed:
            await self._fail_if_retry_budget_exhausted(plan_id, now=now)
            raise RuntimeError("Download plan is leased by another worker")
        response = DownloadPlanResponse.model_validate(claimed)
        response.file_name = getattr(manifest, "file_name", None)
        response.target_folder = await self._plan_target_folder(claimed)
        return response

    async def update_chunk_progress(
        self,
        plan_id: str,
        chunk_id: str,
        payload: TransferChunkProgressCreate,
        *,
        expected_consumer_id: Optional[str] = None,
    ) -> TransferChunkResponse:
        plan = await self.plan_repo.get_by_plan_id_for_update(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        if expected_consumer_id is not None and plan.consumer_id != expected_consumer_id:
            raise PermissionError("Access denied to another consumer's download plan")
        await self._require_plan_manifest_access(plan)
        await self._require_plan_data_plane(plan, for_update=True)
        chunk = await self.chunk_repo.get_by_chunk_id(chunk_id)
        if not chunk or chunk.plan_id != plan_id:
            raise LookupError(f"Transfer chunk {chunk_id} not found")

        now = datetime.utcnow()
        if plan.claimed_by != payload.worker_id:
            raise PermissionError("Download plan is claimed by another worker")
        self._validate_chunk_attempt(plan, chunk, payload)
        if chunk.status == "completed":
            if (
                payload.attempt_scope == "chunk"
                and payload.status == "completed"
                and payload.bytes_completed == chunk.length
            ):
                return TransferChunkResponse.model_validate(chunk)
            if payload.attempt_scope in {"endpoint", "provider"}:
                # A consumer that races two Providers for one chunk may report
                # the loser's failure after the winner committed.  It is
                # evidence only and never reopens hash-verified progress.
                return TransferChunkResponse.model_validate(chunk)
            raise ValueError("A completed chunk cannot be changed")
        if plan.status != "running":
            raise ValueError(f"Download plan is {plan.status}, not running")
        if not plan.lease_expires_at or plan.lease_expires_at <= now:
            raise RuntimeError("Download plan lease has expired")
        if payload.attempt_scope == "endpoint":
            # Endpoint failures are path-selection evidence. They are not a
            # provider retry and never change durable, hash-verified progress.
            return TransferChunkResponse.model_validate(chunk)
        if payload.attempt_scope == "chunk" and payload.bytes_completed < chunk.bytes_completed:
            raise ValueError("Chunk progress cannot move backwards")
        if payload.bytes_completed > chunk.length:
            raise ValueError("Chunk progress exceeds chunk length")
        if payload.status == "completed" and payload.bytes_completed != chunk.length:
            raise ValueError("A completed chunk must report its full length")

        values = self._chunk_progress_values(chunk, payload, now)
        updated = await self.chunk_repo.update_progress(
            chunk_id,
            previous_bytes=chunk.bytes_completed,
            values=values,
        )
        if not updated:
            raise RuntimeError("Chunk progress changed concurrently; refresh and retry")

        progress_bytes, completed_count, chunk_count = await self.chunk_repo.progress_for_plan(plan_id)
        renewed_lease = now + timedelta(seconds=max(getattr(settings.transfer, "lease_seconds", 60), 15))
        if plan.lease_expires_at and plan.lease_expires_at > renewed_lease:
            renewed_lease = plan.lease_expires_at
        plan_values = {
            "progress_bytes": min(progress_bytes, plan.requested_length),
            "lease_expires_at": renewed_lease,
        }
        if chunk_count and completed_count == chunk_count:
            # The consumer still has to fsync and atomically rename its .part
            # file.  Only the subsequent success report may close the plan.
            plan_values["progress_bytes"] = plan.requested_length
        elif updated.status == "failed":
            plan_values.update({"status": "failed", "lease_expires_at": None})
            await self.request_repo.update_by_request_id(plan.request_id, {"status": "pending"})
        await self.plan_repo.update_by_plan_id(plan_id, plan_values)
        return TransferChunkResponse.model_validate(updated)

    async def update_chunk_progress_batch(
        self,
        plan_id: str,
        payload: TransferChunkProgressBatchCreate,
        *,
        expected_consumer_id: Optional[str] = None,
    ) -> TransferChunkProgressBatchResponse:
        """Apply a batch of chunk progress updates in one transaction without locking every provider inventory."""
        plan = await self.plan_repo.get_by_plan_id_for_update(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        if expected_consumer_id is not None and plan.consumer_id != expected_consumer_id:
            raise PermissionError("Access denied to another consumer's download plan")
        await self._require_plan_manifest_access(plan)

        now = datetime.utcnow()
        chunks_list = await self.chunk_repo.list_for_plan(plan_id)
        chunks_by_id = {c.chunk_id: c for c in chunks_list}
        updated_count = 0
        any_failed = False

        for item in payload.items:
            chunk = chunks_by_id.get(item.chunk_id)
            if not chunk or chunk.plan_id != plan_id:
                raise LookupError(f"Transfer chunk {item.chunk_id} not found")
            if plan.claimed_by != item.worker_id:
                raise PermissionError("Download plan is claimed by another worker")
            self._validate_chunk_attempt(plan, chunk, item)
            if chunk.status == "completed":
                if (
                    item.attempt_scope == "chunk"
                    and item.status == "completed"
                    and item.bytes_completed == chunk.length
                ):
                    continue
                if item.attempt_scope in {"endpoint", "provider"}:
                    continue
                raise ValueError("A completed chunk cannot be changed")
            if plan.status != "running":
                raise ValueError(f"Download plan is {plan.status}, not running")
            if not plan.lease_expires_at or plan.lease_expires_at <= now:
                raise RuntimeError("Download plan lease has expired")
            if item.attempt_scope == "endpoint":
                continue
            if item.attempt_scope == "chunk" and item.bytes_completed < chunk.bytes_completed:
                raise ValueError("Chunk progress cannot move backwards")
            if item.bytes_completed > chunk.length:
                raise ValueError("Chunk progress exceeds chunk length")
            if item.status == "completed" and item.bytes_completed != chunk.length:
                raise ValueError("A completed chunk must report its full length")

            values = self._chunk_progress_values(chunk, item, now)
            updated = await self.chunk_repo.update_progress(
                item.chunk_id,
                previous_bytes=chunk.bytes_completed,
                values=values,
            )
            if not updated:
                raise RuntimeError("Chunk progress changed concurrently; refresh and retry")
            chunks_by_id[item.chunk_id] = updated
            updated_count += 1
            if updated.status == "failed":
                any_failed = True

        progress_bytes, completed_count, chunk_count = await self.chunk_repo.progress_for_plan(plan_id)
        effective_progress = min(progress_bytes, plan.requested_length)
        if updated_count > 0:
            renewed_lease = now + timedelta(seconds=max(getattr(settings.transfer, "lease_seconds", 60), 15))
            if plan.lease_expires_at and plan.lease_expires_at > renewed_lease:
                renewed_lease = plan.lease_expires_at
            plan_values: dict[str, Any] = {
                "progress_bytes": effective_progress,
                "lease_expires_at": renewed_lease,
            }
            if chunk_count and completed_count == chunk_count:
                plan_values["progress_bytes"] = plan.requested_length
                effective_progress = plan.requested_length
            elif any_failed:
                plan_values.update({"status": "failed", "lease_expires_at": None})
                await self.request_repo.update_by_request_id(plan.request_id, {"status": "pending"})
            await self.plan_repo.update_by_plan_id(plan_id, plan_values)
        return TransferChunkProgressBatchResponse(
            updated=updated_count,
            progress_bytes=effective_progress,
        )

    async def apply_plan_action(self, plan_id: str, action: str) -> DownloadPlanResponse:
        plan = await self.plan_repo.get_by_plan_id_for_update(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        await self._require_plan_manifest_access(plan)
        now = datetime.utcnow()
        values: dict = {}
        if action == "pause":
            if plan.status not in {"active", "running"}:
                raise ValueError(f"Cannot pause a {plan.status} plan")
            values = {"status": "paused", "lease_expires_at": None}
        elif action == "resume":
            if plan.status != "paused":
                raise ValueError(f"Cannot resume a {plan.status} plan")
            values = {"status": "active", "claimed_by": None, "lease_expires_at": None}
        elif action == "cancel":
            if plan.status in {"completed", "cancelled"}:
                raise ValueError(f"Cannot cancel a {plan.status} plan")
            values = {"status": "cancelled", "cancelled_at": now, "lease_expires_at": None}
            await self.request_repo.update_by_request_id(plan.request_id, {"status": "cancelled"})
        else:
            raise ValueError(f"Unsupported plan action {action}")
        updated = await self.plan_repo.update_by_plan_id(plan_id, values)
        # This method is exposed only to transfer administrators.  A claimed
        # plan can still carry a live short-term provider capability, which is
        # never part of an operator response.
        return self._overview_plan_response(updated)

    async def list_candidate_providers(self, request_id: str, limit: int = 20) -> TransferCandidateResponse:
        await self._apply_active_strategy()
        return await self._score_candidate_providers(request_id, limit=limit)

    async def preview_candidate_providers(self, request_id: str, weights, limit: int = 20) -> TransferCandidateResponse:
        await self._apply_active_strategy()
        original = await self._score_candidate_providers(request_id, limit=limit)
        original_multipliers = dict(self.provider_selector.weight_multipliers)
        try:
            self.provider_selector.set_weight_multipliers(weights)
            preview = await self._score_candidate_providers(request_id, limit=limit)
        finally:
            self.provider_selector.weight_multipliers = original_multipliers
        preview.preview_impact = self._candidate_preview_impact(original, preview)
        return preview

    async def preview_recent_request_impact(
        self,
        weights,
        consumer_id: str | None = None,
        status_filter: str | None = None,
        limit: int = 20,
        candidate_limit: int = 10,
    ) -> TransferStrategyImpactResponse:
        requests = (
            await self.request_repo.list_for_consumer(consumer_id, limit=limit)
            if consumer_id
            else await self.request_repo.list_recent(limit=limit)
        )
        if status_filter:
            requests = [request for request in requests if request.status == status_filter]

        items: list[TransferStrategyImpactItem] = []
        for request in requests:
            try:
                preview = await self.preview_candidate_providers(request.request_id, weights, limit=candidate_limit)
                impact = preview.preview_impact
                items.append(
                    TransferStrategyImpactItem(
                        request_id=request.request_id,
                        content_hash=request.content_hash,
                        original_top_provider_id=impact.original_top_provider_id if impact else None,
                        preview_top_provider_id=impact.preview_top_provider_id if impact else None,
                        changed=bool(impact and impact.changed),
                        score_delta=impact.score_delta if impact else 0.0,
                        candidate_count=len(preview.candidates),
                        rejected_count=len(preview.rejected),
                    )
                )
            except TransferAuthorizationError:
                # Do not turn an ACL denial into a successful aggregate
                # response.  Callers must receive the same generic denial as
                # the single-request candidate endpoint.
                raise
            except Exception as exc:
                items.append(
                    TransferStrategyImpactItem(
                        request_id=request.request_id,
                        content_hash=request.content_hash,
                        error=str(exc),
                    )
                )

        comparable_count = sum(1 for item in items if item.original_top_provider_id and item.preview_top_provider_id and not item.error)
        changed_count = sum(1 for item in items if item.changed and not item.error)
        no_candidate_count = sum(1 for item in items if not item.error and not item.preview_top_provider_id)
        error_count = sum(1 for item in items if item.error)
        changed_ratio = (changed_count / comparable_count) if comparable_count else 0.0
        risk_level, risk_reason = self._strategy_impact_risk_level(
            changed_ratio=changed_ratio,
            changed_count=changed_count,
            comparable_count=comparable_count,
            error_count=error_count,
            no_candidate_count=no_candidate_count,
        )
        return TransferStrategyImpactResponse(
            checked_count=len(items),
            comparable_count=comparable_count,
            changed_count=changed_count,
            unchanged_count=max(comparable_count - changed_count, 0),
            no_candidate_count=no_candidate_count,
            error_count=error_count,
            changed_ratio=round(changed_ratio, 4),
            risk_level=risk_level,
            risk_reason=risk_reason,
            items=items,
        )

    def _strategy_impact_risk_level(
        self,
        changed_ratio: float,
        changed_count: int,
        comparable_count: int,
        error_count: int,
        no_candidate_count: int,
    ) -> tuple[str, str]:
        if error_count:
            return "high", f"{error_count} requests failed impact evaluation"
        if comparable_count == 0:
            return "high", "No comparable requests are available for impact evaluation"
        if changed_ratio >= 0.5 or changed_count >= 5:
            return "high", f"{changed_count}/{comparable_count} comparable requests would switch top provider"
        if changed_count > 0:
            return "medium", f"{changed_count}/{comparable_count} comparable requests would switch top provider"
        if no_candidate_count:
            return "medium", f"{no_candidate_count} requests have no preview candidate"
        return "low", "No comparable requests changed top provider"

    async def _score_candidate_providers(self, request_id: str, limit: int = 20) -> TransferCandidateResponse:
        request = await self.request_repo.get_by_request_id(request_id)
        if not request:
            raise LookupError(f"Transfer request {request_id} not found")

        # Candidate/provider metadata is still actionable (it reveals where a
        # protected object can be fetched), so apply the same manifest gate as
        # request creation and plan execution.
        manifest_repo = getattr(self, "manifest_repo", None)
        authorizer = getattr(self, "manifest_access_authorizer", None)
        if manifest_repo is None and authorizer is None:
            # Compatibility for legacy, minimal service doubles.
            pass
        else:
            await self._require_plan_manifest_access(
                SimpleNamespace(
                    content_hash=request.content_hash,
                    consumer_id=request.consumer_id,
                )
            )

        candidates = await self.inventory_repo.list_for_content(request.content_hash, limit=500)
        constraints = self.provider_selector.parse_constraints(request.constraints_json)
        request_priority = int(getattr(request, "priority", 0) or 0)
        scored, rejected = await self.provider_selector.score_inventory_with_rejections(
            candidates,
            exclude_provider_ids={request.consumer_id},
            constraints=constraints,
            request_priority=request_priority,
        )
        plans = await self.plan_repo.list_for_request(request_id, limit=10)
        selected_provider_id = None
        for plan in plans:
            if plan.status != "active":
                continue
            providers = self._providers_from_plan(plan.selected_providers_json)
            selected_provider_id = sorted(providers)[0] if providers else None
            if selected_provider_id:
                break

        return TransferCandidateResponse(
            request_id=request.request_id,
            content_hash=request.content_hash,
            selected_provider_id=selected_provider_id,
            candidates=[self._candidate_response(item) for item in scored[:limit]],
            rejected=[self._rejected_response(item) for item in rejected[:limit]],
        )

    async def list_plans_for_request(self, request_id: str, limit: int = 20) -> List[DownloadPlanResponse]:
        plans = await self.plan_repo.list_for_request(request_id, limit=limit)
        for plan in plans:
            await self._require_plan_manifest_access(plan)
        # This is an administrator/audit listing, not the node worker claim
        # path. Do not replicate short-lived provider bearer credentials into
        # a broad control-plane response.
        return [self._overview_plan_response(plan) for plan in plans]

    async def list_plans_for_consumer(
        self,
        consumer_id: str,
        status: Optional[str] = "active",
        limit: int = 100,
        worker_id: Optional[str] = None,
    ) -> List[DownloadPlanResponse]:
        await self._require_consumer_data_plane(consumer_id)
        plans = await self.plan_repo.list_for_consumer(
            consumer_id,
            status=status,
            limit=limit,
            worker_id=worker_id,
        )
        responses: list[DownloadPlanResponse] = []
        file_names: dict[str, Optional[str]] = {}
        for plan in plans:
            # The route already checks node ownership.  Re-check the durable
            # manifest policy here so revocation takes effect for an existing
            # plan and for non-HTTP/internal callers alike.
            manifest = await self._require_plan_manifest_access(plan)
            if plan.content_hash not in file_names:
                file_names[plan.content_hash] = getattr(manifest, "file_name", None)
            item = DownloadPlanResponse.model_validate(plan)
            item.file_name = file_names.get(plan.content_hash)
            responses.append(item)
        return responses

    async def get_overview(self, limit: int = 20) -> TransferOverviewResponse:
        request_counts = await self.request_repo.count_by_status()
        plan_counts = await self.plan_repo.count_by_status()
        report_summary = await self.report_repo.summary()
        failures = await self.report_repo.failures_by_error_code(limit=10)
        provider_window = max(limit, 100)
        recent_requests = await self.request_repo.list_recent(limit=limit)
        provider_plans = await self.plan_repo.list_recent(limit=provider_window)
        provider_reports = await self.report_repo.list_recent(limit=provider_window)
        recent_plans = provider_plans[:limit]
        recent_reports = provider_reports[:limit]

        metrics = TransferOverviewMetrics(
            request_count=sum(request_counts.values()),
            planned_request_count=request_counts.get("planned", 0),
            pending_request_count=request_counts.get("pending", 0),
            completed_request_count=request_counts.get("completed", 0),
            plan_count=sum(plan_counts.values()),
            active_plan_count=(
                plan_counts.get("active", 0)
                + plan_counts.get("running", 0)
                + plan_counts.get("paused", 0)
            ),
            running_plan_count=plan_counts.get("running", 0),
            paused_plan_count=plan_counts.get("paused", 0),
            completed_plan_count=plan_counts.get("completed", 0),
            failed_plan_count=plan_counts.get("failed", 0),
            cancelled_plan_count=plan_counts.get("cancelled", 0),
            report_count=report_summary["report_count"],
            success_report_count=report_summary["success_report_count"],
            failed_report_count=report_summary["failed_report_count"],
            success_rate=(
                report_summary["success_report_count"] / report_summary["report_count"]
                if report_summary["report_count"]
                else None
            ),
            bytes_transferred=report_summary["bytes_transferred"],
            avg_mbps=report_summary["avg_mbps"],
        )

        providers = self._provider_summaries(provider_plans, provider_reports)
        if not providers:
            providers = await self._provider_summaries_from_nodes(limit=limit)
            metrics.compatibility_mode = True
            metrics.node_count = len(providers)
            metrics.online_node_count = sum(1 for item in providers if item.node_status in {"healthy", "enabled", "active"})

        return TransferOverviewResponse(
            metrics=metrics,
            failures=[TransferFailureSummary(error_code=code, count=count) for code, count in failures],
            providers=providers,
            recent_requests=await self._attach_request_file_names(recent_requests),
            # A dashboard only needs plan state.  Never put provider bearer
            # credentials into a broad overview response; workers receive
            # short-lived tokens only from the claim/get-plan data path after
            # the node ACL gate has passed.
            recent_plans=[self._overview_plan_response(item) for item in recent_plans],
            recent_reports=[TransferReportResponse.model_validate(item) for item in recent_reports],
        )

    @staticmethod
    def _overview_plan_response(plan: object) -> DownloadPlanResponse:
        response = DownloadPlanResponse.model_validate(plan)
        response.auth_tokens_json = None
        return response

    async def _provider_summaries_from_nodes(self, limit: int = 20) -> list[TransferProviderSummary]:
        nodes = await self.node_repo.list(limit=limit, offset=0, order_by="updated_at", desc=True)
        summaries: list[TransferProviderSummary] = []
        for node in nodes:
            status_value = self._status_value(node.status)
            summaries.append(
                TransferProviderSummary(
                    provider_id=node.node_id,
                    node_id=node.node_id,
                    node_status=status_value,
                    region=node.region,
                    rtt_ms=node.rtt_ms,
                    free_bandwidth_mbps=node.free_bandwidth_mbps,
                    avg_mbps=node.free_bandwidth_mbps,
                    success_rate=1.0 if status_value in {"healthy", "enabled", "active"} else 0.0,
                    compatibility_source="nodes",
                )
            )
        return summaries

    async def retry_failed_plan(self, plan_id: str) -> DownloadPlanResponse:
        failed_plan = await self.plan_repo.get_by_plan_id(plan_id)
        if not failed_plan:
            raise LookupError(f"Download plan {plan_id} not found")
        await self._require_plan_manifest_access(failed_plan)
        if failed_plan.status != "failed":
            raise ValueError(f"Download plan {plan_id} is not failed")

        request = await self._lock_request(failed_plan.request_id)
        if not request:
            raise LookupError(f"Transfer request {failed_plan.request_id} not found")
        if request.status not in {"pending", "planned"}:
            raise ValueError(f"Transfer request {request.request_id} is {request.status}")
        if await self._live_plan_for_request(request.request_id, now=datetime.utcnow()) is not None:
            raise ValueError(f"Transfer request {request.request_id} already has a live plan")

        failed_providers = self._providers_from_plan(failed_plan.selected_providers_json)
        excluded = {request.consumer_id} | failed_providers
        await self._mark_request_pending(request.request_id)
        try:
            return await self._create_download_plan_for_request(request, exclude_provider_ids=excluded)
        except RuntimeError:
            await self.request_repo.update_by_request_id(request.request_id, {"status": "pending"})
            raise

    async def create_report(self, plan_id: str, payload: TransferReportCreate) -> TransferReportResponse:
        if payload.plan_id and plan_id != payload.plan_id:
            raise ValueError("plan_id in path and payload must match")
        plan = await self.plan_repo.get_by_plan_id_for_update(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        await self._require_plan_manifest_access(plan)
        await self._require_plan_data_plane(plan, for_update=True)

        report_mode = self._report_mode(plan, payload)
        providers_used: set[str] = set()
        failed_provider_ids = self._reported_failed_provider_ids(plan, payload)
        if payload.success:
            providers_used = await self._verified_success_providers(plan, payload)

        values = payload.model_dump()
        values["plan_id"] = plan_id
        values["report_id"] = values.get("report_id") or f"rep_{uuid.uuid4().hex[:16]}"
        report = await self.report_repo.create(**values)

        if report_mode == "record_only":
            return TransferReportResponse.model_validate(report)

        for provider_id in sorted(failed_provider_ids):
            await self._mark_failed_provider(plan, provider_id)

        if report_mode == "record_failed":
            await self._retry_after_failed_plan(
                plan,
                failed_provider_ids=failed_provider_ids,
            )
            return TransferReportResponse.model_validate(report)

        if payload.success:
            completed_at = datetime.utcnow()
            await self.plan_repo.update_by_plan_id(
                plan_id,
                {
                    "status": "completed",
                    "progress_bytes": plan.requested_length,
                    "completed_at": completed_at,
                    "lease_expires_at": None,
                },
            )
            await self.request_repo.update_by_request_id(plan.request_id, {"status": "completed"})
            await self._mark_successful_providers(plan, providers_used)
            await self._record_landing(plan, payload, completed_at)
            if plan.request_id.startswith(("dist_seed_", "dist_delivery_")):
                from app.services.distribution_service import record_stage_result
                await record_stage_result(self.request_repo.session, plan, payload)
        else:
            await self.plan_repo.update_by_plan_id(plan_id, {"status": "failed", "lease_expires_at": None})
            # Another plan for the same request may already have delivered it.
            await self._mark_request_pending(plan.request_id)
            await self._retry_after_failed_plan(
                plan,
                failed_provider_ids=failed_provider_ids,
            )

        return TransferReportResponse.model_validate(report)

    async def _plan_target_folder(self, plan) -> Optional[str]:
        get_request = getattr(self.request_repo, "get_by_request_id", None)
        if get_request is None:
            return None
        request = await get_request(plan.request_id)
        return getattr(request, "target_folder", None) if request is not None else None

    @staticmethod
    def _reported_path(value: Any) -> Optional[str]:
        """Keep a consumer-reported path only if it is a plain absolute path."""
        if not isinstance(value, str):
            return None
        value = value.strip()
        if not value or len(value) > MAX_LANDING_PATH or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            return None
        posix_absolute = value.startswith("/")
        windows_absolute = re.match(r"^[A-Za-z]:[\\/]", value) is not None
        if not (posix_absolute or windows_absolute):
            return None
        if any(part == ".." for part in re.split(r"[\\/]", value)):
            return None
        return value

    async def _record_landing(self, plan, payload: TransferReportCreate, landed_at: datetime) -> None:
        """入库确认: record where a verified full copy now lives.

        Only full-file plans land; partial ranges are reads, not stored copies.
        The success evidence was already verified by _verified_success_providers.
        """
        if plan.requested_offset != 0 or plan.requested_length != plan.total_bytes:
            return
        session = getattr(self.request_repo, "session", None)
        if session is None:
            return
        repo = FileLandingRepository(session)
        if await repo.get_by_plan_id(plan.plan_id) is not None:
            return
        metadata = self._report_metadata(payload, required=True)
        get_node = getattr(self.node_repo, "get_by_node_id", None)
        consumer = await get_node(plan.consumer_id) if get_node is not None else None
        roles = node_roles(consumer) if consumer is not None else set()
        await repo.create(
            landing_id=f"land_{uuid.uuid4().hex[:16]}",
            plan_id=plan.plan_id,
            request_id=plan.request_id,
            content_hash=plan.content_hash,
            node_id=plan.consumer_id,
            storage_node=bool(roles & {"storage", "nas"}),
            size_bytes=int(plan.total_bytes),
            verification="full_hash" if metadata.get("full_hash_verified") is True else "chunk_hashes",
            stored_path=self._reported_path(metadata.get("output_path")),
            library_path=self._reported_path(metadata.get("library_path")),
            target_folder=await self._plan_target_folder(plan),
            landed_at=landed_at,
        )

    async def _retry_after_failed_plan(
        self,
        failed_plan,
        *,
        failed_provider_ids: set[str],
    ) -> Optional[DownloadPlanResponse]:
        if failed_plan.request_id.startswith(("dist_seed_", "dist_delivery_")):
            # The bounded two-hop task fails explicitly; a new task can choose
            # another VPS. Ordinary transfer auto-retries cannot escape its role.
            from app.services.distribution_service import task_for_request
            task = await task_for_request(self.request_repo.session, failed_plan.request_id, lock=True)
            task.status = "failed"
            task.error_code = "transfer_failed"
            await self.request_repo.session.flush()
            return None
        request = await self._lock_request(failed_plan.request_id)
        if not request:
            return None
        # A late or repeated failure report must not re-download a request that
        # another plan completed, or add a second plan beside a live one.
        if request.status not in {"pending", "planned"}:
            return None
        if await self._live_plan_for_request(request.request_id, now=datetime.utcnow()) is not None:
            return None
        excluded = {request.consumer_id} | failed_provider_ids
        try:
            return await self._create_download_plan_for_request(request, exclude_provider_ids=excluded)
        except RuntimeError:
            await self._mark_request_pending(request.request_id)
            return None

    async def _verified_success_providers(
        self,
        plan,
        payload: TransferReportCreate,
    ) -> set[str]:
        chunks = await self.chunk_repo.list_for_plan(plan.plan_id)
        if not chunks:
            raise ValueError("Successful report requires durable chunk evidence")
        incomplete = [
            chunk.chunk_id
            for chunk in chunks
            if chunk.status != "completed" or chunk.bytes_completed != chunk.length
        ]
        if incomplete:
            raise ValueError("Successful report requires every chunk to be verified")

        metadata = self._report_metadata(payload, required=True)
        if metadata.get("content_hash") != plan.content_hash:
            raise ValueError("Successful report content_hash does not match the plan")
        if metadata.get("chunk_count") != len(chunks):
            raise ValueError("Successful report chunk_count does not match the plan")

        reported_range = metadata.get("range")
        expected_range = {
            "offset": plan.requested_offset,
            "length": plan.requested_length,
            "total_bytes": plan.total_bytes,
        }
        if reported_range != expected_range:
            raise ValueError("Successful report range does not match the plan")

        full_hash_verified = metadata.get("full_hash_verified") is True
        verification = metadata.get("verification")
        if full_hash_verified:
            if metadata.get("actual_hash") != plan.content_hash:
                raise ValueError("Successful report full-file hash does not match the plan")
            if metadata.get("partial_range") is not False:
                raise ValueError("A partial range cannot claim full-file hash verification")
        else:
            if verification != "chunk_hashes":
                raise ValueError("Successful report requires hash verification evidence")
            if any(not chunk.sha256 for chunk in chunks):
                raise ValueError("Successful report references a chunk without a hash")
            if metadata.get("verified_chunk_count") != len(chunks):
                raise ValueError("Successful report did not verify every chunk hash")

        providers_used = metadata.get("providers_used")
        if not isinstance(providers_used, dict):
            raise ValueError("Successful report requires providers_used evidence")
        chunk_by_id = {chunk.chunk_id: chunk for chunk in chunks}
        if set(providers_used) != set(chunk_by_id):
            raise ValueError("Successful report providers_used does not cover every chunk")
        selected_provider_ids = self._providers_from_plan(plan.selected_providers_json)
        actual_provider_ids: set[str] = set()
        for chunk_id, provider_id in providers_used.items():
            if not isinstance(provider_id, str) or provider_id != chunk_by_id[chunk_id].provider_id:
                raise ValueError("Successful report provider does not match chunk evidence")
            if provider_id not in selected_provider_ids:
                raise ValueError("Successful report provider is not part of the plan")
            actual_provider_ids.add(provider_id)
        return actual_provider_ids

    def _reported_failed_provider_ids(
        self,
        plan,
        payload: TransferReportCreate,
    ) -> set[str]:
        metadata = self._report_metadata(payload, required=False)
        raw = metadata.get("providers_failed", [])
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            raise ValueError("Failed report providers_failed must be a list of provider IDs")
        provider_ids = set(raw)
        if not provider_ids.issubset(self._providers_from_plan(plan.selected_providers_json)):
            raise ValueError("Failed report references a provider outside the plan")
        return provider_ids

    @staticmethod
    def _report_metadata(
        payload: TransferReportCreate,
        *,
        required: bool,
    ) -> dict:
        if not payload.metadata_json:
            if required:
                raise ValueError("Successful report requires verification metadata")
            return {}
        try:
            metadata = json.loads(payload.metadata_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Transfer report metadata_json is invalid") from exc
        if not isinstance(metadata, dict):
            raise ValueError("Transfer report metadata_json must be an object")
        return metadata

    async def _mark_failed_provider(self, plan, provider_id: str) -> None:
        inventory = await self.inventory_repo.get_for_provider_content(
            provider_id,
            plan.content_hash,
        )
        previous_failures = inventory.failure_count if inventory else 0
        cooldown_seconds = self._cooldown_seconds(previous_failures)
        await self.inventory_repo.mark_failure(
            provider_id,
            plan.content_hash,
            cooldown_until=datetime.utcnow() + timedelta(seconds=cooldown_seconds),
        )
        await self.reputation_repo.mark_failure(provider_id)

    def _cooldown_seconds(self, previous_failures: int) -> int:
        base_seconds = max(settings.transfer.provider_cooldown_base_seconds, 0)
        max_seconds = max(settings.transfer.provider_cooldown_max_seconds, base_seconds)
        exponent_cap = max(settings.transfer.provider_cooldown_exponent_cap, 0)
        multiplier = 2 ** min(max(previous_failures, 0), exponent_cap)
        return min(base_seconds * multiplier, max_seconds)

    async def _mark_successful_providers(self, plan, provider_ids: set[str]) -> None:
        for provider_id in sorted(provider_ids):
            await self.inventory_repo.mark_success(provider_id, plan.content_hash)
            await self.reputation_repo.mark_success(provider_id)

    async def list_reports_for_plan(self, plan_id: str, limit: int = 100) -> List[TransferReportResponse]:
        plan = await self.plan_repo.get_by_plan_id(plan_id)
        if not plan:
            raise LookupError(f"Download plan {plan_id} not found")
        await self._require_plan_manifest_access(plan)
        reports = await self.report_repo.list_for_plan(plan_id, limit=limit)
        return [TransferReportResponse.model_validate(report) for report in reports]

    async def _provider_endpoint_candidates(
        self,
        inventory,
        node: NodeORM,
        content_hash: str,
        *,
        consumer_id: str,
        trust_domain: str = "default",
        rate_allocation: TransferRateAllocation | None = None,
    ) -> list[dict[str, str]]:
        """Build identity-bound LocalAPI and TLS provider candidates.

        Provider metadata may suggest a TLS URL, but it can never assert a
        LocalAPI transport or a Headscale peer identity.  Cleartext remote
        candidates are constructed exclusively from the current authoritative
        Headscale bindings for both participants.
        """
        now = datetime.utcnow()
        binding = await self._transfer_identity_binding(
            provider_id=node.node_id,
            consumer_id=consumer_id,
            trust_domain=trust_domain,
            now=now,
            for_update=False,
        )
        authority_fields = {
            "overlay_provider": binding.overlay_provider,
            "expected_provider_peer_id": binding.provider_peer_id,
            "expected_consumer_peer_id": binding.consumer_peer_id,
        }

        # ``expected_address`` is present only on a candidate built by this
        # control plane from an authoritative provider identity.  A provider's
        # metadata is reduced to a URL before it reaches the candidate filter.
        raw_candidates: list[tuple[str, str | None]] = [
            (self._provider_endpoint_for_host(address, content_hash), address)
            for address in binding.provider_addresses
        ]
        raw_candidates.extend(
            (url, None) for url in self._inventory_endpoint_urls(inventory)
        )

        default_endpoint = self._default_provider_endpoint(node, content_hash)
        raw_candidates.append((default_endpoint, None))

        candidates: list[dict[str, str]] = []
        seen: set[str] = set()
        reverse_file_path = f"/r/{node.node_id}/agent/files/{content_hash}"
        for url, authoritative_address in raw_candidates:
            if not url or url in seen:
                continue
            if has_reverse_relay_path(url):
                if not (
                    is_reverse_relay_endpoint(url, settings.data_plane.reverse_relay_origin, node.node_id)
                    and unquote(urlsplit(url).path) == reverse_file_path
                ):
                    continue
            if authoritative_address is not None:
                # The URL was generated locally from the canonical literal IP;
                # no DNS name, metadata label, or ordinary TCP fallback is
                # accepted for a WireGuard assertion.
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "http"
                    or parsed.hostname != authoritative_address
                    or not is_overlay_address(authoritative_address)
                ):
                    continue
                candidate = {
                    "url": url,
                    "path_type": "overlay",
                    "transport_mode": "tailscale_localapi",
                    **authority_fields,
                    "expected_address": authoritative_address,
                    "transport_security": "wireguard",
                }
            else:
                # Metadata, endpoint hints, and node inventory may contribute
                # only generic TLS URLs (plus the deliberate same-node
                # loopback test boundary in Headscale mode).  Every authority
                # field is supplied by this service, never copied from the raw
                # candidate.
                if binding.overlay_provider == "direct_https":
                    if urlsplit(url).scheme != "https" or not self._safe_provider_endpoint(
                        url, allow_loopback=False
                    ):
                        continue
                else:
                    allow_loopback = node.node_id == consumer_id
                    if not self._safe_provider_endpoint(url, allow_loopback=allow_loopback):
                        continue
                candidate = {
                    "url": url,
                    "path_type": self._endpoint_path_type(url),
                    "transport_security": data_endpoint_transport_security(url),
                    **authority_fields,
                }
            seen.add(url)
            candidates.append(candidate)
        if not candidates:
            raise RuntimeError(f"Provider {node.node_id} has no safe data endpoint")
        return self._ordered_endpoint_candidates(candidates, rate_allocation)

    @classmethod
    def _ordered_endpoint_candidates(
        cls,
        candidates: list[dict[str, str]],
        rate_allocation: TransferRateAllocation | None,
    ) -> list[dict[str, str]]:
        ordered = list(candidates)
        decision = cls._endpoint_order_decision(ordered, rate_allocation)
        if decision["preferred_transport"] == "https":
            ordered.sort(
                key=lambda item: (
                    0 if cls._is_https_candidate(item) else 1,
                    0 if item.get("transport_mode") == "tailscale_localapi" else 1,
                )
            )
        elif decision["preferred_transport"] == "tailscale_localapi":
            ordered.sort(
                key=lambda item: (
                    0
                    if item.get("transport_mode") == "tailscale_localapi"
                    else 1
                    if cls._is_https_candidate(item)
                    else 2,
                )
            )
        if len(ordered) <= 8:
            return ordered
        bounded = ordered[:8]
        # Keep one independently secured fallback when both transport classes
        # exist, even if many Overlay identities would otherwise fill the cap.
        for predicate in (
            cls._is_https_candidate,
            lambda item: item.get("transport_mode") == "tailscale_localapi",
        ):
            if any(predicate(item) for item in ordered) and not any(
                predicate(item) for item in bounded
            ):
                bounded[-1] = next(item for item in ordered if predicate(item))
        return bounded

    @classmethod
    def _endpoint_order_decision(
        cls,
        candidates: list[dict[str, str]],
        rate_allocation: TransferRateAllocation | None,
    ) -> dict[str, object]:
        has_https = any(cls._is_https_candidate(item) for item in candidates)
        has_localapi = any(
            item.get("transport_mode") == "tailscale_localapi"
            and item.get("transport_security") == "wireguard"
            for item in candidates
        )
        allocation_reasons = set(rate_allocation.reasons) if rate_allocation else set()
        circuit_open = bool(
            rate_allocation
            and (
                cls._rate_allocation_circuit_open(rate_allocation)
                or "https_selected_for_localapi_circuit" in allocation_reasons
            )
        )
        path_type = rate_allocation.path_type if rate_allocation else "unobserved"
        network_path_type = (
            rate_allocation.network_path_type if rate_allocation else "unobserved"
        )
        requested_transport = (
            rate_allocation.preferred_transport if rate_allocation else "tailscale_localapi"
        )
        if requested_transport == "https" and has_https:
            preferred_transport = "https"
        elif requested_transport == "tailscale_localapi" and has_localapi:
            preferred_transport = "tailscale_localapi"
        elif has_https:
            preferred_transport = "https"
        elif has_localapi:
            preferred_transport = "tailscale_localapi"
        else:
            preferred_transport = "local"
        selection_reasons = [
            reason
            for reason in (rate_allocation.reasons if rate_allocation else ())
            if reason.startswith(
                (
                    "https_selected_",
                    "https_timed_",
                    "localapi_selected_",
                    "safe_https_",
                    "https_circuit_open_",
                )
            )
        ]
        if selection_reasons:
            reason_code = selection_reasons[-1]
        elif preferred_transport == "https" and not has_localapi:
            reason_code = "https_only"
        elif preferred_transport == "tailscale_localapi":
            reason_code = "localapi_default"
        elif has_https:
            reason_code = "https_only"
        else:
            reason_code = "local_endpoint_only"
        return {
            "preferred_transport": preferred_transport,
            "preferred_path": path_type,
            "reason_code": reason_code,
            "path_type": path_type,
            "network_path_type": network_path_type,
            "circuit_open": circuit_open,
            "https_available": has_https,
            "localapi_available": has_localapi,
            "qos_guarantee": False,
        }

    @staticmethod
    def _is_https_candidate(candidate: dict[str, str]) -> bool:
        url = str(candidate.get("url") or "")
        return (
            candidate.get("transport_security") == "tls"
            and urlsplit(url).scheme == "https"
        )

    @classmethod
    def _inventory_has_safe_https_candidate(cls, inventory: object) -> bool:
        return any(
            urlsplit(url).scheme == "https"
            and cls._safe_provider_endpoint(url, allow_loopback=False)
            for url in cls._inventory_endpoint_urls(inventory)
        )

    @staticmethod
    def _inventory_endpoint_urls(inventory: object) -> tuple[str, ...]:
        urls: list[str] = []
        try:
            metadata = json.loads(
                str(getattr(inventory, "metadata_json", "{}") or "{}")
            )
        except (TypeError, json.JSONDecodeError):
            metadata = {}
        raw_candidates = (
            metadata.get("endpoint_candidates") if isinstance(metadata, dict) else None
        )
        if isinstance(raw_candidates, list):
            for raw in raw_candidates[:8]:
                if isinstance(raw, str):
                    value = raw.strip()
                elif isinstance(raw, dict):
                    value = str(
                        raw.get("url") or raw.get("endpoint") or ""
                    ).strip()
                else:
                    value = ""
                if value:
                    urls.append(value)
        endpoint_hint = str(
            getattr(inventory, "endpoint_hint", "") or ""
        ).strip()
        if endpoint_hint:
            urls.append(endpoint_hint)
        return tuple(dict.fromkeys(urls))

    @staticmethod
    def _safe_provider_endpoint(value: str, *, allow_loopback: bool = True) -> bool:
        return is_safe_data_endpoint(value, allow_loopback=allow_loopback)

    @staticmethod
    def _endpoint_path_type(endpoint: str) -> str:
        return data_endpoint_path_type(endpoint)

    @staticmethod
    def _identity_trust_domain(identity: object) -> str | None:
        try:
            metadata = json.loads(str(getattr(identity, "metadata_json", "{}") or "{}"))
        except (TypeError, ValueError):
            return None
        if not isinstance(metadata, dict):
            return None
        if "trust_domain" not in metadata:
            return "default"
        if metadata.get("trust_domain_source") != "control_plane":
            return None
        domain = metadata.get("trust_domain")
        return domain if isinstance(domain, str) and domain else None

    @staticmethod
    def _canonical_headscale_peer_id(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        if not _HEADSCALE_PEER_ID_RE.fullmatch(value):
            return None
        return value if int(value) <= _MAX_HEADSCALE_PEER_ID else None

    @staticmethod
    def _identity_overlay_addresses(identity: object) -> tuple[str, ...]:
        try:
            raw = json.loads(str(getattr(identity, "addresses_json", "[]") or "[]"))
        except (TypeError, ValueError):
            return ()
        if not isinstance(raw, list):
            return ()
        addresses: list[str] = []
        seen: set[str] = set()
        for value in raw:
            if not isinstance(value, str):
                continue
            try:
                canonical = str(ipaddress.ip_address(value))
            except ValueError:
                continue
            if not is_overlay_address(canonical) or canonical in seen:
                continue
            seen.add(canonical)
            addresses.append(canonical)
        return tuple(addresses[:8])

    async def _authoritative_headscale_identity(
        self,
        node_id: str,
        *,
        trust_domain: str,
        now: datetime,
        for_update: bool,
    ) -> tuple[object, str]:
        network_repo = getattr(self, "network_repo", None)
        identities = getattr(network_repo, "identities", None)
        if not callable(identities):
            raise TransferAuthorizationError("Headscale identity authority is unavailable")
        kwargs = {"node_id": node_id, "limit": 32}
        if for_update:
            kwargs["for_update"] = True
        rows = await identities(**kwargs)
        active = [
            identity
            for identity in rows
            if getattr(identity, "provider", None) == "headscale"
            and getattr(identity, "state", None) == IdentityState.BOUND.value
            and (
                getattr(identity, "expires_at", None) is None
                or getattr(identity, "expires_at") > now
            )
            and self._identity_trust_domain(identity) == trust_domain
        ]
        if len(active) != 1:
            raise TransferAuthorizationError(
                f"Node {node_id} has no unambiguous active Headscale identity"
            )
        peer_id = self._canonical_headscale_peer_id(
            getattr(active[0], "provider_node_id", None)
        )
        if peer_id is None:
            raise TransferAuthorizationError(
                f"Node {node_id} has an invalid Headscale peer identity"
            )
        return active[0], peer_id

    async def _headscale_identity_binding(
        self,
        *,
        provider_id: str,
        consumer_id: str,
        trust_domain: str,
        now: datetime,
        for_update: bool,
    ) -> _HeadscaleIdentityBinding:
        provider_identity, provider_peer_id = await self._authoritative_headscale_identity(
            provider_id,
            trust_domain=trust_domain,
            now=now,
            for_update=for_update,
        )
        if consumer_id == provider_id:
            consumer_peer_id = provider_peer_id
        else:
            _consumer_identity, consumer_peer_id = await self._authoritative_headscale_identity(
                consumer_id,
                trust_domain=trust_domain,
                now=now,
                for_update=for_update,
            )
        return _HeadscaleIdentityBinding(
            provider_peer_id=provider_peer_id,
            consumer_peer_id=consumer_peer_id,
            provider_addresses=self._identity_overlay_addresses(provider_identity),
        )

    @staticmethod
    def _direct_https_enabled() -> bool:
        return bool(getattr(settings.data_plane, "direct_https_enabled", False))

    async def _transfer_identity_binding(
        self,
        *,
        provider_id: str,
        consumer_id: str,
        trust_domain: str,
        now: datetime,
        for_update: bool,
    ) -> _HeadscaleIdentityBinding:
        try:
            return await self._headscale_identity_binding(
                provider_id=provider_id,
                consumer_id=consumer_id,
                trust_domain=trust_domain,
                now=now,
                for_update=for_update,
            )
        except TransferAuthorizationError:
            if not self._direct_https_enabled():
                raise
            return _HeadscaleIdentityBinding(
                provider_peer_id=provider_id,
                consumer_peer_id=consumer_id,
                provider_addresses=(),
                overlay_provider="direct_https",
            )

    def _persisted_provider_payloads(self, raw: str | None) -> list[dict[str, object]]:
        try:
            payloads = json.loads(raw or "[]")
        except (TypeError, json.JSONDecodeError) as exc:
            raise TransferAuthorizationError("Download plan provider authority is invalid") from exc
        if not isinstance(payloads, list) or not payloads or len(payloads) > 32:
            raise TransferAuthorizationError("Download plan provider authority is invalid")
        result: list[dict[str, object]] = []
        seen: set[str] = set()
        for payload in payloads:
            if not isinstance(payload, dict):
                raise TransferAuthorizationError("Download plan provider authority is invalid")
            provider_id = payload.get("provider_id")
            if (
                not isinstance(provider_id, str)
                or not provider_id
                or provider_id != provider_id.strip()
                or len(provider_id) > 128
                or provider_id in seen
            ):
                raise TransferAuthorizationError("Download plan provider authority is invalid")
            seen.add(provider_id)
            result.append(payload)
        return result

    def _validate_persisted_provider_candidates(
        self,
        provider_payload: dict[str, object],
        binding: _HeadscaleIdentityBinding,
        *,
        content_hash: str,
        same_node: bool,
    ) -> None:
        raw_candidates = provider_payload.get("endpoint_candidates")
        if (
            not isinstance(raw_candidates, list)
            or not raw_candidates
            or len(raw_candidates) > 8
        ):
            raise TransferAuthorizationError("Download plan endpoint authority is invalid")

        generic_keys = {
            "url",
            "path_type",
            "transport_security",
            "overlay_provider",
            "expected_provider_peer_id",
            "expected_consumer_peer_id",
        }
        localapi_keys = generic_keys | {"transport_mode", "expected_address"}
        expected_authority = {
            "overlay_provider": binding.overlay_provider,
            "expected_provider_peer_id": binding.provider_peer_id,
            "expected_consumer_peer_id": binding.consumer_peer_id,
        }
        urls: set[str] = set()
        expected_file_path = f"/agent/files/{quote(content_hash, safe=':')}"
        for candidate in raw_candidates:
            if not isinstance(candidate, dict):
                raise TransferAuthorizationError("Download plan endpoint authority is invalid")
            url = candidate.get("url")
            if (
                not isinstance(url, str)
                or not url
                or url != url.strip()
                or url in urls
            ):
                raise TransferAuthorizationError("Download plan endpoint authority is invalid")
            for name, expected in expected_authority.items():
                if candidate.get(name) != expected:
                    raise TransferAuthorizationError(
                        "Download plan Headscale identity binding has changed"
                    )
            urls.add(url)

            transport_mode = candidate.get("transport_mode")
            if transport_mode is not None:
                if (
                    binding.overlay_provider != "headscale"
                    or transport_mode != "tailscale_localapi"
                    or set(candidate) != localapi_keys
                ):
                    raise TransferAuthorizationError("Download plan endpoint authority is invalid")
                expected_address = candidate.get("expected_address")
                if (
                    not isinstance(expected_address, str)
                    or expected_address not in binding.provider_addresses
                ):
                    raise TransferAuthorizationError(
                        "Download plan Headscale address binding has changed"
                    )
                parsed = urlsplit(url)
                try:
                    port = parsed.port
                except ValueError as exc:
                    raise TransferAuthorizationError(
                        "Download plan endpoint authority is invalid"
                    ) from exc
                if (
                    parsed.scheme != "http"
                    or parsed.hostname != expected_address
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.query
                    or parsed.fragment
                    or port is None
                    or parsed.path != expected_file_path
                    or not is_overlay_address(expected_address)
                    or candidate.get("path_type") != "overlay"
                    or candidate.get("transport_security") != "wireguard"
                ):
                    raise TransferAuthorizationError("Download plan endpoint authority is invalid")
                continue

            if set(candidate) != generic_keys:
                raise TransferAuthorizationError("Download plan endpoint authority is invalid")
            if has_reverse_relay_path(url):
                provider_id = str(provider_payload.get("provider_id") or "")
                if not (
                    is_reverse_relay_endpoint(url, settings.data_plane.reverse_relay_origin, provider_id)
                    and unquote(urlsplit(url).path) == f"/r/{provider_id}/agent/files/{content_hash}"
                ):
                    raise TransferAuthorizationError("Download plan reverse relay authority has changed")
            if binding.overlay_provider == "direct_https":
                if urlsplit(url).scheme != "https" or not self._safe_provider_endpoint(
                    url, allow_loopback=False
                ):
                    raise TransferAuthorizationError("Download plan endpoint authority is invalid")
            elif not self._safe_provider_endpoint(url, allow_loopback=same_node):
                raise TransferAuthorizationError("Download plan endpoint authority is invalid")
            if (
                candidate.get("path_type") != self._endpoint_path_type(url)
                or candidate.get("transport_security")
                != data_endpoint_transport_security(url)
            ):
                raise TransferAuthorizationError("Download plan endpoint authority is invalid")

        endpoint = provider_payload.get("endpoint")
        if not isinstance(endpoint, str) or endpoint not in urls:
            raise TransferAuthorizationError("Download plan endpoint authority is invalid")

    def _provider_endpoint_for_host(self, host: str, content_hash: str) -> str:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            authority = host.rstrip(".")
        else:
            authority = f"[{address}]" if address.version == 6 else str(address)
        port = max(getattr(settings.transfer, "provider_port", 18080), 1)
        encoded_hash = quote(content_hash, safe=":")
        return f"http://{authority}:{port}/agent/files/{encoded_hash}"

    def _default_provider_endpoint(self, node: NodeORM, content_hash: str) -> str:
        return self._provider_endpoint_for_host(node.ip_address, content_hash)

    def _split_csv(self, value: str) -> list[str]:
        return [item.strip().lower() for item in value.split(",") if item.strip()]

    def _manifest_chunk_hashes(self, raw: str | None) -> list[str] | None:
        if not raw:
            return None
        try:
            values = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return None
        return [str(value) for value in values] if isinstance(values, list) else None

    def _issue_transfer_token(
        self,
        node_token: str,
        *,
        provider_id: str,
        consumer_id: str,
        content_hash: str,
        plan_id: str,
        overlay_provider: str,
        provider_peer_id: str,
        consumer_peer_id: str,
        expires_at: datetime,
        range_start: int,
        range_length: int,
    ) -> str:
        from app.agent.transfer_auth import issue_transfer_token

        return issue_transfer_token(
            node_token,
            provider_id=provider_id,
            consumer_id=consumer_id,
            content_hash=content_hash,
            plan_id=plan_id,
            overlay_provider=overlay_provider,
            provider_peer_id=provider_peer_id,
            consumer_peer_id=consumer_peer_id,
            expires_at=expires_at,
            range_start=range_start,
            range_length=range_length,
        )

    async def _refreshed_auth_tokens(
        self,
        plan,
        expires_at: datetime,
        *,
        trust_domain: str = "default",
        lock_context: bool = True,
    ) -> str:
        await self._require_plan_data_plane(plan, for_update=lock_context)
        provider_payloads = self._persisted_provider_payloads(
            plan.selected_providers_json
        )
        now = datetime.utcnow()
        tokens: dict[str, dict[str, str]] = {}
        for provider_payload in provider_payloads:
            provider_id = str(provider_payload["provider_id"])
            binding = await self._transfer_identity_binding(
                provider_id=provider_id,
                consumer_id=plan.consumer_id,
                trust_domain=trust_domain,
                now=now,
                for_update=lock_context,
            )
            self._validate_persisted_provider_candidates(
                provider_payload,
                binding,
                content_hash=plan.content_hash,
                same_node=provider_id == plan.consumer_id,
            )
            node = await self.node_repo.get_by_node_id(provider_id)
            if not node:
                raise RuntimeError(f"Provider {provider_id} has no node credential")
            node_token = self._node_token_for_signing(node)
            tokens[provider_id] = {
                "token": self._issue_transfer_token(
                    node_token,
                    provider_id=provider_id,
                    consumer_id=plan.consumer_id,
                    content_hash=plan.content_hash,
                    plan_id=plan.plan_id,
                    overlay_provider=binding.overlay_provider,
                    provider_peer_id=binding.provider_peer_id,
                    consumer_peer_id=binding.consumer_peer_id,
                    expires_at=expires_at,
                    range_start=plan.requested_offset,
                    range_length=plan.requested_length,
                ),
                "expires_at": expires_at.isoformat(),
            }
        return json.dumps(tokens, ensure_ascii=False)

    def _report_mode(self, plan, payload: TransferReportCreate) -> str:
        if payload.success and payload.error_code:
            raise ValueError("A successful report cannot include an error_code")
        if payload.success and payload.bytes_transferred != plan.requested_length:
            raise ValueError("Successful report bytes must match the requested length")
        if not payload.success and not payload.error_code:
            raise ValueError("A failed report must include an error_code")
        if plan.status == "completed":
            if payload.success and payload.bytes_transferred == plan.requested_length:
                return "record_only"
            raise ValueError("A completed download plan cannot be changed")
        if plan.status == "failed" and not payload.success:
            return "record_failed"
        if plan.status in {"cancelled", "failed", "paused"}:
            raise ValueError(f"Download plan is {plan.status}")
        if plan.status != "running":
            raise ValueError(f"Download plan is {plan.status}, not running")
        return "finalize"

    def _chunk_progress_values(self, chunk, payload: TransferChunkProgressCreate, now: datetime) -> dict:
        values = {
            "bytes_completed": (
                chunk.bytes_completed
                if payload.attempt_scope == "provider"
                else payload.bytes_completed
            ),
            "status": payload.status,
            "error_code": payload.error_code,
            "error_message": payload.error_message,
            "started_at": chunk.started_at or now,
        }
        if payload.status == "completed":
            if payload.provider_id != chunk.provider_id:
                # Keep the chunk's candidate set intact: the Provider that
                # served it becomes the assignee, the previous one an alternate.
                alternates = [
                    provider_id
                    for provider_id in self._provider_ids_json(chunk.alternate_provider_ids_json)
                    if provider_id != payload.provider_id
                ]
                alternates.append(chunk.provider_id)
                values["alternate_provider_ids_json"] = json.dumps(alternates, ensure_ascii=False)
            values["provider_id"] = payload.provider_id
            values["error_code"] = None
            values["error_message"] = None
            values["completed_at"] = now
            return values
        if payload.status != "failed":
            return values

        attempt_count = chunk.attempt_count + 1
        values["attempt_count"] = attempt_count
        if attempt_count >= chunk.max_attempts:
            values["status"] = "failed"
            return values

        alternates = self._provider_ids_json(chunk.alternate_provider_ids_json)
        if payload.provider_id != chunk.provider_id:
            # A reassigned attempt failed; the planned assignee is untouched.
            values["status"] = "pending"
            return values
        if alternates:
            next_provider = alternates.pop(0)
            alternates.append(chunk.provider_id)
            values["provider_id"] = next_provider
            values["alternate_provider_ids_json"] = json.dumps(alternates, ensure_ascii=False)
        values["status"] = "pending"
        return values

    def _validate_chunk_attempt(self, plan, chunk, payload: TransferChunkProgressCreate) -> None:
        # Consumers schedule chunks dynamically (see DownloadPlanResponse
        # .chunk_reassignment): any Provider planned for this chunk, primary or
        # alternate, may serve it.  The assignment below is bookkeeping only.
        if payload.provider_id != chunk.provider_id and payload.provider_id not in set(
            self._provider_ids_json(chunk.alternate_provider_ids_json)
        ):
            raise ValueError(
                "Chunk attempt provider is not planned for this chunk"
            )
        provider_payload = self._provider_payload_for_id(
            plan.selected_providers_json,
            payload.provider_id,
        )
        if provider_payload is None:
            raise ValueError("Chunk attempt provider is not part of the download plan")

        if payload.attempt_scope in {"endpoint", "provider"}:
            if payload.status != "failed":
                raise ValueError("Endpoint and provider attempts must report failed status")
        elif payload.status == "failed":
            raise ValueError("A failed chunk event must identify a provider attempt")

        if payload.attempt_scope == "endpoint":
            if payload.endpoint_candidate_index is None:
                raise ValueError("Endpoint attempt requires endpoint_candidate_index")
            self._validate_endpoint_candidate_index(
                provider_payload,
                payload.endpoint_candidate_index,
            )
        elif payload.endpoint_candidate_index is not None:
            self._validate_endpoint_candidate_index(
                provider_payload,
                payload.endpoint_candidate_index,
            )

        if payload.status == "completed" and not payload.resumed:
            if payload.endpoint_candidate_index is None:
                raise ValueError(
                    "Completed network chunk requires endpoint_candidate_index"
                )
        if payload.resumed and not (
            payload.attempt_scope == "chunk" and payload.status == "completed"
        ):
            raise ValueError("Only a completed chunk can be reported as resumed")

    @staticmethod
    def _provider_payload_for_id(raw: str | None, provider_id: str) -> dict | None:
        if not raw:
            return None
        try:
            providers = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(providers, list):
            return None
        for provider in providers:
            if isinstance(provider, dict) and str(provider.get("provider_id") or "") == provider_id:
                return provider
        return None

    @staticmethod
    def _validate_endpoint_candidate_index(provider_payload: dict, candidate_index: int) -> None:
        candidates = provider_payload.get("endpoint_candidates")
        if not isinstance(candidates, list) or candidate_index >= len(candidates):
            raise ValueError("Endpoint attempt candidate is not part of the download plan")

    def _provider_ids_json(self, raw: str | None) -> list[str]:
        if not raw:
            return []
        try:
            values = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return []
        return [str(value) for value in values if value] if isinstance(values, list) else []

    async def _apply_active_strategy(self) -> None:
        weights = await self.strategy_service.active_weights()
        self.provider_selector.set_weight_multipliers(weights)

    def _candidate_preview_impact(self, original: TransferCandidateResponse, preview: TransferCandidateResponse) -> TransferCandidateImpact:
        original_top = original.candidates[0] if original.candidates else None
        preview_top = preview.candidates[0] if preview.candidates else None
        original_score_by_provider = {candidate.provider_id: float(candidate.score or 0) for candidate in original.candidates}
        preview_score = float(preview_top.score or 0) if preview_top else 0.0
        original_score = original_score_by_provider.get(preview_top.provider_id, 0.0) if preview_top else 0.0
        return TransferCandidateImpact(
            original_top_provider_id=original_top.provider_id if original_top else None,
            preview_top_provider_id=preview_top.provider_id if preview_top else None,
            changed=bool(original_top and preview_top and original_top.provider_id != preview_top.provider_id),
            score_delta=round(preview_score - original_score, 4),
        )

    def _candidate_response(self, scored) -> TransferCandidateProvider:
        inventory = scored.inventory
        node = scored.node
        return TransferCandidateProvider(
            provider_id=inventory.provider_id,
            inventory_id=inventory.inventory_id,
            endpoint=inventory.endpoint_hint or self._default_provider_endpoint(node, inventory.content_hash),
            protocols=self._split_csv(inventory.protocols),
            score=round(scored.score, 4),
            reason=scored.reason,
            score_breakdown=scored.score_breakdown or {},
            region=node.region,
            node_status=self._status_value(node.status),
            rtt_ms=node.rtt_ms,
            free_bandwidth_mbps=node.free_bandwidth_mbps,
            current_load=inventory.current_load,
            max_bandwidth_mbps=inventory.max_bandwidth_mbps,
            reputation_score=inventory.reputation_score,
            global_reputation_score=(scored.global_reputation.reputation_score if scored.global_reputation else None),
        )

    def _rejected_response(self, rejected) -> TransferRejectedProvider:
        inventory = rejected.inventory
        node = rejected.node
        return TransferRejectedProvider(
            provider_id=inventory.provider_id,
            inventory_id=inventory.inventory_id,
            reason_code=rejected.reason_code,
            reason=rejected.reason,
            detail=rejected.detail or {},
            region=node.region if node else None,
            node_status=self._status_value(node.status) if node else None,
            protocols=self._split_csv(inventory.protocols),
            current_load=inventory.current_load,
            max_bandwidth_mbps=inventory.max_bandwidth_mbps,
            cooldown_until=inventory.cooldown_until,
            expires_at=inventory.expires_at,
        )

    def _status_value(self, status) -> str:
        return status.value if hasattr(status, "value") else str(status) if status is not None else ""

    def _provider_summaries(self, plans, reports) -> list[TransferProviderSummary]:
        stats: dict[str, dict] = {}
        plan_providers: dict[str, list[str]] = {}

        for plan in plans:
            providers = sorted(self._providers_from_plan(plan.selected_providers_json))
            if not providers:
                continue
            plan_providers[plan.plan_id] = providers
            for provider_id in providers:
                provider_stats = stats.setdefault(provider_id, self._empty_provider_stats())
                provider_stats["plan_count"] += 1

        for report in reports:
            for provider_id in plan_providers.get(report.plan_id, []):
                provider_stats = stats.setdefault(provider_id, self._empty_provider_stats())
                provider_stats["report_count"] += 1
                provider_stats["bytes_transferred"] += int(report.bytes_transferred or 0)
                if report.success:
                    provider_stats["success_report_count"] += 1
                else:
                    provider_stats["failed_report_count"] += 1
                if report.avg_mbps is not None:
                    provider_stats["avg_mbps_total"] += float(report.avg_mbps)
                    provider_stats["avg_mbps_count"] += 1

        summaries = []
        for provider_id, provider_stats in stats.items():
            report_count = provider_stats["report_count"]
            avg_mbps_count = provider_stats["avg_mbps_count"]
            summaries.append(
                TransferProviderSummary(
                    provider_id=provider_id,
                    plan_count=provider_stats["plan_count"],
                    report_count=report_count,
                    success_report_count=provider_stats["success_report_count"],
                    failed_report_count=provider_stats["failed_report_count"],
                    bytes_transferred=provider_stats["bytes_transferred"],
                    avg_mbps=(provider_stats["avg_mbps_total"] / avg_mbps_count if avg_mbps_count else None),
                    success_rate=(provider_stats["success_report_count"] / report_count if report_count else None),
                )
            )

        return sorted(
            summaries,
            key=lambda item: (item.report_count, item.plan_count, item.bytes_transferred, item.provider_id),
            reverse=True,
        )[:20]

    def _empty_provider_stats(self) -> dict:
        return {
            "plan_count": 0,
            "report_count": 0,
            "success_report_count": 0,
            "failed_report_count": 0,
            "bytes_transferred": 0,
            "avg_mbps_total": 0.0,
            "avg_mbps_count": 0,
        }

    def _providers_from_plan(self, selected_providers_json: str) -> set[str]:
        try:
            providers = json.loads(selected_providers_json or "[]")
        except json.JSONDecodeError:
            return set()
        return {
            str(provider.get("provider_id"))
            for provider in providers
            if isinstance(provider, dict) and provider.get("provider_id")
        }

    async def _select_manifest_for_query(self, query: str, require_exact: bool = False):
        normalized = query.strip()
        exact = await self.manifest_repo.get_by_content_hash(normalized)
        if exact:
            return exact
        matches = await self.manifest_repo.search_manifests(query=normalized, limit=20)
        if require_exact:
            lowered = normalized.lower()
            for manifest in matches:
                if (manifest.file_name or "").lower() == lowered or manifest.content_hash.lower() == lowered:
                    return manifest
            return None
        return matches[0] if matches else None
