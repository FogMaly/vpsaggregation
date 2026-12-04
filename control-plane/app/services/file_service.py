"""
File manifest and provider inventory service.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import List, Optional
from urllib.parse import urlsplit

from app.agent.data_endpoint_policy import (
    is_authorized_provider_endpoint_for_node,
    is_overlay_address,
    is_reverse_relay_endpoint,
)
from app.core.config import settings
from app.core.enums import NodeStatus
from app.core.storage_credentials import StorageCredentialCipher
from app.core.file_access_policy import normalized_file_access_policy
from app.core.file_access_policy import (
    canonical_allowed_file_principals,
    parse_allowed_file_principals,
    validate_file_principal,
    validate_file_trust_domain,
)
from app.models.file import (
    FileAvailabilityResponse,
    FileAccessPolicyResponse,
    FileManifestCreate,
    FileManifestResponse,
    ProviderAvailabilitySummary,
    ProviderInventoryCreate,
    ProviderInventoryResponse,
    ProviderProfileResponse,
    ProviderInventoryUpdate,
    StorageBackupFileSummary,
    StorageOverviewMetrics,
    StorageOverviewResponse,
    StorageBackendResponse,
)
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.strategy_repo import TransferStrategyRepository
from app.services.provider_selection_service import ProviderSelectionService
from app.services.file_access_service import (
    AuthoritativeManifestAccessService,
    ManifestAccessAuthorizer,
)
from app.services.strategy_service import StrategyService
from app.services.data_plane_status_service import (
    DataPlaneStatusError,
    DataPlaneStatusService,
)


class FileService:
    def __init__(
        self,
        manifest_repo: FileManifestRepository,
        inventory_repo: ProviderInventoryRepository,
        node_repo: NodeRepository,
        reputation_repo: ProviderReputationRepository | None = None,
        strategy_service: StrategyService | None = None,
        manifest_access_authorizer: ManifestAccessAuthorizer | None = None,
        data_plane_status_service: DataPlaneStatusService | None = None,
    ):
        self.manifest_repo = manifest_repo
        self.inventory_repo = inventory_repo
        self.node_repo = node_repo
        self.reputation_repo = reputation_repo or ProviderReputationRepository(inventory_repo.session)
        self.strategy_service = strategy_service or StrategyService(TransferStrategyRepository(inventory_repo.session))
        self.provider_selector = ProviderSelectionService(node_repo, self.reputation_repo)
        self.data_plane_status_service = (
            data_plane_status_service
            or DataPlaneStatusService(DataPlaneStatusRepository(inventory_repo.session))
        )
        self.manifest_access_authorizer = (
            manifest_access_authorizer or AuthoritativeManifestAccessService()
        )

    def storage_backend(self) -> StorageBackendResponse:
        backend = (settings.storage.backend or "internal").strip().lower()
        endpoint_url = settings.storage.endpoint_url.strip() or None
        public_endpoint_url = settings.storage.public_endpoint_url.strip() or endpoint_url
        device_id = settings.storage.device_id.strip() or None
        device_label = settings.storage.device_label.strip() or None
        s3_compatible = backend in {"garage", "seaweedfs", "minio", "s3"}
        configured = bool(endpoint_url and settings.storage.bucket) if s3_compatible else bool(device_id)
        mode = "s3-compatible" if s3_compatible else "assigned-device" if configured else "unassigned"
        return StorageBackendResponse(
            backend=backend,
            mode=mode,
            configured=configured,
            credential_encryption_configured=StorageCredentialCipher().available,
            endpoint_url=endpoint_url if configured else None,
            public_endpoint_url=public_endpoint_url if configured else None,
            region=settings.storage.region if (s3_compatible and configured) else None,
            bucket=settings.storage.bucket if (s3_compatible and configured) else None,
            device_id=device_id if configured else None,
            device_label=device_label if configured else None,
            force_path_style=settings.storage.force_path_style,
            min_replicas=settings.storage.min_replicas,
            preferred_backends=[item.strip() for item in settings.storage.preferred_backends.split(",") if item.strip()],
            api="s3" if s3_compatible else "internal",
            recommendation="Assign one storage device first; Garage is preferred when an object-storage backend is needed, while SeaweedFS and MinIO can be used through S3-compatible endpoints.",
        )

    async def upsert_manifest(
        self,
        payload: FileManifestCreate,
        *,
        actor_node_id: str | None = None,
    ) -> FileManifestResponse:
        """Create or update a manifest, optionally under a node owner boundary.

        Internal reconciliation/import jobs intentionally omit ``actor_node_id``
        and are already authenticated by their caller.  HTTP node principals
        must pass it: a node may create manifests only for itself and may update
        only manifests whose canonical owner is that same node.  This prevents
        an arbitrary provider that knows a content hash from replacing the ACL
        or trust-domain policy on somebody else's manifest.
        """
        existing = await self.manifest_repo.get_by_content_hash(payload.content_hash)
        supplied = payload.model_fields_set

        if actor_node_id is not None:
            if actor_node_id != payload.created_by:
                raise PermissionError("manifest creator must match the authenticated node")
            expected_owner = f"node:{actor_node_id}"
            if existing is not None and existing.owner_principal != expected_owner:
                raise PermissionError("only the manifest owner may update its policy")
            requested_owner = payload.owner_principal
            if requested_owner is not None and requested_owner != expected_owner:
                raise PermissionError("a node cannot assign a manifest to another principal")
            requested_domain = payload.trust_domain if "trust_domain" in supplied else None
            if requested_domain is not None:
                existing_domain = existing.trust_domain if existing is not None else "default"
                if requested_domain != existing_domain:
                    # Trust-domain membership is control-plane authority.  A
                    # node owner may retain an existing domain but cannot mint
                    # a new one through the inventory endpoint.
                    raise PermissionError("trust-domain changes require control-plane authority")

        values = payload.model_dump()
        policy = normalized_file_access_policy(
            created_by=payload.created_by,
            owner_principal=(
                payload.owner_principal
                if "owner_principal" in supplied or existing is None
                else existing.owner_principal
            ),
            trust_domain=(
                payload.trust_domain
                if "trust_domain" in supplied or existing is None
                else existing.trust_domain
            ),
            allowed_principals_json=(
                payload.allowed_principals_json
                if "allowed_principals_json" in supplied or existing is None
                else existing.allowed_principals_json
            ),
            required_posture_json=(
                payload.required_posture_json
                if "required_posture_json" in supplied or existing is None
                else existing.required_posture_json
            ),
        )
        values.update(policy)
        manifest = await self.manifest_repo.upsert_manifest(values)
        return FileManifestResponse.model_validate(manifest)

    async def get_manifest(self, content_hash: str) -> Optional[FileManifestResponse]:
        manifest = await self.manifest_repo.get_by_content_hash(content_hash)
        return FileManifestResponse.model_validate(manifest) if manifest else None

    async def grant_node_access(
        self,
        content_hash: str,
        consumer_id: str,
        *,
        expected_trust_domain: str,
    ) -> FileAccessPolicyResponse:
        return await self._mutate_node_access(
            content_hash,
            consumer_id,
            expected_trust_domain=expected_trust_domain,
            grant=True,
        )

    async def revoke_node_access(
        self,
        content_hash: str,
        consumer_id: str,
        *,
        expected_trust_domain: str,
    ) -> FileAccessPolicyResponse:
        return await self._mutate_node_access(
            content_hash,
            consumer_id,
            expected_trust_domain=expected_trust_domain,
            grant=False,
        )

    async def _mutate_node_access(
        self,
        content_hash: str,
        consumer_id: str,
        *,
        expected_trust_domain: str,
        grant: bool,
    ) -> FileAccessPolicyResponse:
        getter = getattr(self.manifest_repo, "get_by_content_hash_for_update", None)
        if not callable(getter):
            raise RuntimeError("manifest locking repository is unavailable")
        manifest = await getter(content_hash)
        if manifest is None:
            raise LookupError(f"File manifest {content_hash} not found")
        expected_domain = validate_file_trust_domain(expected_trust_domain)
        if manifest.trust_domain != expected_domain:
            raise ValueError("File trust domain changed; request a new approval")

        principal = validate_file_principal(f"node:{consumer_id}")
        if not grant and principal == manifest.owner_principal:
            raise ValueError("The manifest owner cannot be revoked from its own file")
        # A grant is meaningful only for an active, authoritative Overlay
        # identity in this exact trust domain. Revocation remains possible even
        # after the node is disabled or its identity disappears.
        if grant:
            await self.manifest_access_authorizer.require_domain_membership(
                manifest,
                consumer_id,
                for_update=True,
            )

        allowed = list(parse_allowed_file_principals(manifest.allowed_principals_json))
        if grant and principal not in allowed:
            allowed.append(principal)
        elif not grant:
            allowed = [item for item in allowed if item != principal]
        manifest.allowed_principals_json = canonical_allowed_file_principals(
            json.dumps(sorted(allowed), ensure_ascii=False)
        )
        manifest.updated_at = datetime.utcnow()
        await self.manifest_repo.session.flush()
        return FileAccessPolicyResponse(
            content_hash=manifest.content_hash,
            owner_principal=manifest.owner_principal,
            trust_domain=manifest.trust_domain,
            allowed_principals=list(
                parse_allowed_file_principals(manifest.allowed_principals_json)
            ),
            updated_at=manifest.updated_at,
        )

    async def list_manifests(self, limit: int = 100, offset: int = 0) -> List[FileManifestResponse]:
        manifests = await self.manifest_repo.list(limit=limit, offset=offset, order_by="created_at", desc=True)
        return [FileManifestResponse.model_validate(item) for item in manifests]

    async def search_manifests(
        self,
        query: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[FileManifestResponse]:
        manifests = await self.manifest_repo.search_manifests(query=query, limit=limit, offset=offset)
        return [FileManifestResponse.model_validate(item) for item in manifests]

    async def search_with_availability(
        self,
        query: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        providers_per_file: int = 5,
        constraints_json: Optional[str] = None,
    ) -> List[FileAvailabilityResponse]:
        manifests = await self.manifest_repo.search_manifests(query=query, limit=limit, offset=offset)
        constraints = self.provider_selector.parse_constraints(constraints_json)
        results: list[FileAvailabilityResponse] = []
        for manifest in manifests:
            providers = await self._available_provider_summaries(manifest.content_hash, limit=100, constraints=constraints)
            results.append(
                FileAvailabilityResponse(
                    manifest=FileManifestResponse.model_validate(manifest),
                    available_provider_count=len(providers),
                    best_provider=providers[0] if providers else None,
                    providers=providers[:providers_per_file],
                )
            )
        return results

    async def storage_overview(self, limit: int = 50, bytes_transferred: int = 0) -> StorageOverviewResponse:
        manifests = await self.list_manifests(limit=limit, offset=0)
        if not manifests:
            return StorageOverviewResponse(
                metrics=StorageOverviewMetrics(bytes_transferred=bytes_transferred),
                files=[],
            )
        batch_loader = getattr(self.inventory_repo, "list_for_contents", None)
        if callable(batch_loader):
            raw_grouped = await batch_loader({item.content_hash for item in manifests})
            inventory_by_hash = {
                content_hash: [ProviderInventoryResponse.model_validate(row) for row in rows]
                for content_hash, rows in raw_grouped.items()
            }
        else:
            inventory_by_hash = {
                item.content_hash: await self.list_content_providers(item.content_hash, limit=500)
                for item in manifests
            }

        now = datetime.utcnow()
        files: list[StorageBackupFileSummary] = []
        inventory_count = 0
        available_inventory_count = 0
        total_size_bytes = 0
        active_storage_nodes: set[str] = set()
        for manifest in manifests:
            inventory = inventory_by_hash.get(manifest.content_hash, [])
            replica_count = len(inventory)
            available_items = [
                item
                for item in inventory
                if item.status == "available" and (item.expires_at is None or item.expires_at > now)
            ]
            available_count = len(available_items)
            provider_ids = list(dict.fromkeys(item.provider_id for item in available_items if item.provider_id))
            active_storage_nodes.update(provider_ids)
            inventory_count += replica_count
            available_inventory_count += available_count
            total_size_bytes += int(manifest.size_bytes or 0)
            if available_count <= 0:
                backup_state = "missing"
            elif available_count == 1:
                backup_state = "single_replica"
            else:
                backup_state = "replicated"
            last_seen_values = [manifest.updated_at] + [item.updated_at for item in inventory if item.updated_at]
            files.append(
                StorageBackupFileSummary(
                    content_hash=manifest.content_hash,
                    file_name=manifest.file_name,
                    size_bytes=manifest.size_bytes,
                    replica_count=replica_count,
                    available_replica_count=available_count,
                    backup_state=backup_state,
                    last_seen_at=max(last_seen_values) if last_seen_values else manifest.updated_at,
                    node_id=provider_ids[0] if provider_ids else None,
                    provider_ids=provider_ids,
                )
            )
        backed_up_count = sum(1 for item in files if item.available_replica_count > 0)
        metrics = StorageOverviewMetrics(
            file_count=len(files),
            total_size_bytes=total_size_bytes,
            inventory_count=inventory_count,
            available_inventory_count=available_inventory_count,
            backed_up_file_count=backed_up_count,
            missing_backup_count=sum(1 for item in files if item.backup_state == "missing"),
            single_replica_count=sum(1 for item in files if item.backup_state == "single_replica"),
            replicated_file_count=sum(1 for item in files if item.backup_state == "replicated"),
            bytes_transferred=bytes_transferred,
            backup_coverage=(backed_up_count / len(files)) if files else 0.0,
            storage_node_count=len(active_storage_nodes),
        )
        return StorageOverviewResponse(metrics=metrics, files=files)

    async def declare_inventory(
        self,
        provider_id: str,
        payload: ProviderInventoryCreate,
        *,
        actor_node_id: str | None = None,
    ) -> ProviderInventoryResponse:
        if payload.provider_id and provider_id != payload.provider_id:
            raise ValueError("provider_id in path and payload must match")
        if actor_node_id is not None and actor_node_id != provider_id:
            raise PermissionError("inventory provider must match the authenticated node")
        provider = await self.node_repo.get_by_node_id(provider_id)
        if not provider:
            raise LookupError(f"Provider node {provider_id} not found")
        manifest = await self.manifest_repo.get_by_content_hash(payload.content_hash)
        if not manifest:
            raise LookupError(f"File manifest {payload.content_hash} not found")
        if actor_node_id is not None:
            await self.manifest_access_authorizer.require_domain_membership(
                manifest,
                actor_node_id,
            )

        values = payload.model_dump(exclude_unset=True)
        generation_fields = {
            "declared_sequence": values.pop("data_plane_sequence", None),
            "declared_release_sha256": values.pop(
                "data_plane_release_sha256", None
            ),
            "declared_process_id": values.pop("data_plane_process_id", None),
            "declared_process_started_at_unix": values.pop(
                "data_plane_process_started_at_unix", None
            ),
        }
        generation = None
        if all(value is not None for value in generation_fields.values()):
            generation = (
                str(generation_fields["declared_release_sha256"]),
                int(generation_fields["declared_process_id"]),
                int(generation_fields["declared_process_started_at_unix"]),
            )
        if values.get("status", "available") not in {"available", "unavailable"}:
            raise ValueError("inventory status must be available or unavailable")
        if values.get("status", "available") == "available" and generation is None:
            raise DataPlaneStatusError("provider_inventory_generation_required")
        if actor_node_id is not None and values.get("endpoint_hint"):
            self._validate_node_reported_endpoint_hint(
                str(values["endpoint_hint"]),
                provider=provider,
            )
        if actor_node_id is not None:
            if generation is None:
                await self.data_plane_status_service.provider_gate(
                    provider_id, require_verified=False
                )
            else:
                await self.data_plane_status_service.verify_provider_inventory(
                    provider_id,
                    generation=generation,
                    declared_sequence=int(generation_fields["declared_sequence"]),
                )
        values["provider_id"] = provider_id
        values["content_hash"] = payload.content_hash
        values.update(generation_fields)
        if values.get("status", "available") == "available":
            values["unavailable_reason"] = None
            values["unavailable_at"] = None
        else:
            values["unavailable_reason"] = "provider_declared_unavailable"
            values["unavailable_at"] = datetime.utcnow()
        if not await self.inventory_repo.get_for_provider_content(provider_id, payload.content_hash):
            values["inventory_id"] = values.get("inventory_id") or f"inv_{uuid.uuid4().hex[:16]}"
        inventory = await self.inventory_repo.upsert_inventory(values)
        return ProviderInventoryResponse.model_validate(inventory)

    async def list_provider_inventory(self, provider_id: str, limit: int = 100) -> List[ProviderInventoryResponse]:
        items = await self.inventory_repo.list_for_provider(provider_id, limit=limit)
        return [ProviderInventoryResponse.model_validate(item) for item in items]

    async def list_content_providers(self, content_hash: str, limit: int = 100) -> List[ProviderInventoryResponse]:
        items = await self.inventory_repo.list_for_content(content_hash, limit=limit)
        return [ProviderInventoryResponse.model_validate(item) for item in items]

    async def get_provider_profile(self, provider_id: str) -> Optional[ProviderProfileResponse]:
        provider = await self.node_repo.get_by_node_id(provider_id)
        reputation = await self.reputation_repo.get_by_provider_id(provider_id)
        inventory_count = await self.inventory_repo.count_by_provider(provider_id)
        if not provider and not reputation and inventory_count == 0:
            return None
        return await self._provider_profile_response(provider_id, reputation=reputation, provider=provider)

    async def list_provider_profiles(self, limit: int = 100, offset: int = 0) -> List[ProviderProfileResponse]:
        source_limit = max(500, offset + limit)
        reputations = await self.reputation_repo.list_profiles(limit=source_limit, offset=0)
        inventory_provider_ids = await self.inventory_repo.list_provider_ids(limit=source_limit, offset=0)
        provider_nodes = await self.node_repo.list_provider_nodes(limit=source_limit, offset=0)
        all_nodes = await self.node_repo.list(limit=source_limit, offset=0, order_by="updated_at", desc=True)
        provider_ids = {reputation.provider_id for reputation in reputations}
        provider_ids.update(inventory_provider_ids)
        provider_ids.update(node.node_id for node in provider_nodes)
        provider_ids.update(node.node_id for node in all_nodes)

        reputation_by_provider = {reputation.provider_id: reputation for reputation in reputations}
        node_by_provider = {node.node_id: node for node in all_nodes}
        profiles = [
            await self._provider_profile_response(
                provider_id,
                reputation=reputation_by_provider.get(provider_id),
                provider=node_by_provider.get(provider_id),
            )
            for provider_id in provider_ids
        ]
        profiles.sort(
            key=lambda profile: (
                1 if profile.is_registered_node else 0,
                profile.available_inventory_count,
                profile.effective_reputation_score,
                profile.success_rate if profile.success_rate is not None else -1,
                profile.free_bandwidth_mbps or 0,
            ),
            reverse=True,
        )
        return profiles[offset:offset + limit]

    async def _provider_profile_response(self, provider_id: str, reputation=None, provider=None) -> ProviderProfileResponse:
        provider = provider or await self.node_repo.get_by_node_id(provider_id)
        inventory_count = await self.inventory_repo.count_by_provider(provider_id)
        available_inventory_count = await self.inventory_repo.count_by_provider(provider_id, available_only=True)
        success_count = reputation.success_count if reputation else 0
        failure_count = reputation.failure_count if reputation else 0
        total_reports = success_count + failure_count
        raw_reputation = (
            reputation.reputation_score
            if reputation and reputation.reputation_score is not None
            else 1.0
        )
        effective_reputation = self.provider_selector.effective_reputation(
            raw_reputation,
            last_failure_at=reputation.last_failure_at if reputation else None,
        )
        reason = f"success_rate={success_count}/{total_reports}, effective_reputation={effective_reputation:.2f}"
        return ProviderProfileResponse(
            provider_id=provider_id,
            node_id=provider.node_id if provider else None,
            is_registered_node=bool(provider),
            node_status=self.provider_selector.status_value(provider.status) if provider else None,
            region=provider.region if provider else None,
            rtt_ms=provider.rtt_ms if provider else None,
            free_bandwidth_mbps=provider.free_bandwidth_mbps if provider else None,
            inventory_count=inventory_count,
            available_inventory_count=available_inventory_count,
            success_count=success_count,
            failure_count=failure_count,
            success_rate=(success_count / total_reports) if total_reports else None,
            reputation_score=raw_reputation,
            effective_reputation_score=effective_reputation,
            last_success_at=reputation.last_success_at if reputation else None,
            last_failure_at=reputation.last_failure_at if reputation else None,
            reason=reason,
        )

    async def update_inventory(
        self,
        provider_id: str,
        inventory_id: str,
        payload: ProviderInventoryUpdate,
        *,
        actor_node_id: str | None = None,
    ) -> Optional[ProviderInventoryResponse]:
        if actor_node_id is not None and actor_node_id != provider_id:
            raise PermissionError("inventory provider must match the authenticated node")
        existing = await self.inventory_repo.get_by_inventory_id_for_update(inventory_id)
        if not existing or existing.provider_id != provider_id:
            return None
        if actor_node_id is not None:
            manifest = await self.manifest_repo.get_by_content_hash(existing.content_hash)
            if manifest is None:
                return None
            await self.manifest_access_authorizer.require_domain_membership(
                manifest,
                actor_node_id,
            )
        values = payload.model_dump(exclude_unset=True)
        if not values:
            return ProviderInventoryResponse.model_validate(existing)
        if values.get("status") == "available" and existing.status != "available":
            raise PermissionError(
                "unavailable inventory must be restored by a current catalog declaration"
            )
        if values.get("status") not in {None, "available", "unavailable"}:
            raise ValueError("inventory status must be available or unavailable")
        if actor_node_id is not None and values.get("endpoint_hint"):
            provider = await self.node_repo.get_by_node_id(provider_id)
            self._validate_node_reported_endpoint_hint(
                str(values["endpoint_hint"]),
                provider=provider,
            )
        if values.get("status") == "unavailable":
            values["unavailable_reason"] = "provider_declared_unavailable"
            values["unavailable_at"] = datetime.utcnow()
        inventory = await self.inventory_repo.update_by_inventory_id(inventory_id, values)
        return ProviderInventoryResponse.model_validate(inventory) if inventory else None

    async def disable_provider_content(
        self,
        provider_id: str,
        content_hash: str,
        *,
        actor_node_id: str | None = None,
    ) -> bool:
        if actor_node_id is not None and actor_node_id != provider_id:
            raise PermissionError("inventory provider must match the authenticated node")
        existing = await self.inventory_repo.get_for_provider_content(provider_id, content_hash)
        if not existing:
            return False
        if actor_node_id is not None:
            manifest = await self.manifest_repo.get_by_content_hash(content_hash)
            if manifest is None:
                return False
            await self.manifest_access_authorizer.require_domain_membership(
                manifest,
                actor_node_id,
            )
        await self.inventory_repo.update_by_inventory_id(existing.inventory_id, {"status": "unavailable"})
        return True

    async def _apply_active_strategy(self) -> None:
        weights = await self.strategy_service.active_weights()
        self.provider_selector.set_weight_multipliers(weights)

    @staticmethod
    def _validate_node_reported_endpoint_hint(
        endpoint_hint: str,
        *,
        provider,
    ) -> None:
        hint = str(endpoint_hint or "").strip()
        if not hint:
            return
        parsed = urlsplit(hint)
        # Preserve literal Tailnet Overlay IP hints (validated separately against Headscale bindings)
        if parsed.scheme == "http" and parsed.hostname and is_overlay_address(parsed.hostname):
            return
        # Allow admin-provisioned reverse_relay endpoints matching configured origin and node_id
        raw_tags = str(getattr(provider, "tags", "") or "").lower()
        node_id = str(getattr(provider, "node_id", "") or "").strip()
        relay_origin = str(getattr(settings.data_plane, "reverse_relay_origin", "") or "").strip()
        if "reverse_relay" in raw_tags and relay_origin and node_id:
            if is_reverse_relay_endpoint(hint, relay_origin, node_id):
                return
        allow_loopback = settings.environment in {"local", "test"}
        provider_ip = getattr(provider, "ip_address", None) if provider is not None else None
        if not is_authorized_provider_endpoint_for_node(
            hint,
            node_ip=provider_ip,
            allow_loopback_http=allow_loopback,
        ):
            raise ValueError(
                "endpoint_hint must use HTTPS, a valid agent path, and match the node's registered address"
            )

    def is_provider_usable(self, status: NodeStatus | str | None) -> bool:
        value = status.value if isinstance(status, NodeStatus) else str(status) if status is not None else ""
        return value in {NodeStatus.HEALTHY.value, NodeStatus.ENABLED.value, NodeStatus.DEGRADED.value}

    async def _available_provider_summaries(
        self,
        content_hash: str,
        limit: int = 5,
        constraints: Optional[dict] = None,
    ) -> list[ProviderAvailabilitySummary]:
        await self._apply_active_strategy()
        inventory_items = await self.inventory_repo.list_available_for_content(content_hash, limit=100)
        scored_providers = await self.provider_selector.score_inventory(inventory_items, constraints=constraints)
        summaries: list[ProviderAvailabilitySummary] = []
        for scored in scored_providers:
            inventory = scored.inventory
            node = scored.node
            summaries.append(
                ProviderAvailabilitySummary(
                    provider_id=inventory.provider_id,
                    endpoint_hint=inventory.endpoint_hint,
                    protocols=inventory.protocols,
                    max_bandwidth_mbps=inventory.max_bandwidth_mbps,
                    current_load=inventory.current_load,
                    failure_count=inventory.failure_count or 0,
                    success_count=inventory.success_count or 0,
                    reputation_score=self.provider_selector.effective_reputation(
                        inventory.reputation_score,
                        last_failure_at=inventory.last_failure_at,
                    ),
                    global_reputation_score=(
                        self.provider_selector.effective_reputation(
                            scored.global_reputation.reputation_score,
                            last_failure_at=scored.global_reputation.last_failure_at,
                        )
                        if scored.global_reputation
                        else None
                    ),
                    cooldown_until=inventory.cooldown_until,
                    node_status=self.provider_selector.status_value(node.status),
                    region=node.region,
                    rtt_ms=node.rtt_ms,
                    score=round(scored.score, 4),
                    reason=scored.reason,
                )
            )
        return summaries[:limit]
