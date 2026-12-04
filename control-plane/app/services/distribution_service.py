"""Two-hop tasks using the existing authenticated transfer/lease protocol.

The source is an enrolled data source (it may run beside the controller).
Publication never grants file access: source, relay VPS and NAS must already
be authorized for the manifest. Ordinary transfer requests cannot opt into
this task's dynamic scheduling by supplying untrusted constraints.
"""

from datetime import datetime, timedelta
import hashlib
import json
import uuid

from sqlalchemy import and_, exists, or_, select

from app.core.config import settings
from app.core.node_egress_policy import node_egress_rejection
from app.models.distribution import DistributionCreate, DistributionTaskORM
from app.services.distribution_diagnostics import check, disk_code, installation_diagnostic
from app.models.node import NodeORM
from app.models.transfer import DownloadPlanORM, TransferRequestCreate
from app.services.data_plane_status_service import DataPlaneStatusError
from app.services.transfer_service import TransferAuthorizationError


async def reconcile_distribution_failures(session):
    """Set a durable failure for expired tasks or interrupted hop plans."""
    now = datetime.utcnow()
    broken_plan = exists(
        select(DownloadPlanORM.plan_id).where(
            or_(
                DownloadPlanORM.request_id == DistributionTaskORM.seed_request_id,
                DownloadPlanORM.request_id == DistributionTaskORM.delivery_request_id,
            ),
            or_(
                DownloadPlanORM.status.in_(["failed", "cancelled"]),
                and_(
                    DownloadPlanORM.status != "completed",
                    DownloadPlanORM.expires_at <= now,
                ),
            ),
        )
    )
    rows = list(
        (
            await session.execute(
                select(DistributionTaskORM)
                .where(
                    DistributionTaskORM.status.in_(
                        ["seeding", "publishing", "delivering"]
                    ),
                    or_(DistributionTaskORM.expires_at <= now, broken_plan),
                )
                .order_by(DistributionTaskORM.created_at)
                .limit(100)
                .with_for_update(skip_locked=True)
            )
        ).scalars()
    )
    for task in rows:
        task.status = "failed"
        task.error_code = (
            "task_expired" if task.expires_at <= now else "hop_unavailable"
        )
    await session.flush()
    return len(rows)


async def task_for_request(session, request_id, *, lock=False):
    if not request_id.startswith(("dist_seed_", "dist_delivery_")):
        return None
    query = select(DistributionTaskORM).where(
        or_(
            DistributionTaskORM.seed_request_id == request_id,
            DistributionTaskORM.delivery_request_id == request_id,
        )
    )
    if lock:
        query = query.with_for_update()
    task = (await session.execute(query)).scalar_one_or_none()
    if task is None:
        raise RuntimeError("distribution request has no authoritative task")
    return task


async def task_source(session, request):
    task = await task_for_request(session, request.request_id)
    if task is None:
        return None
    seed = request.request_id == task.seed_request_id
    if (
        task.expires_at <= datetime.utcnow()
        or task.status != ("seeding" if seed else "delivering")
        or request.content_hash != task.content_hash
        or request.consumer_id != (task.primary_node_id if seed else task.consumer_id)
        or request.requested_offset != 0
        or request.requested_length != task.size_bytes
        or request.max_parallelism != 1
    ):
        raise RuntimeError("distribution stage is not executable")
    return task.source_node_id if seed else task.primary_node_id


async def record_stage_result(session, plan, payload):
    task = await task_for_request(session, plan.request_id, lock=True)
    if task is None:
        return
    if task.status in {"completed", "failed"}:
        return
    if not payload.success:
        task.status = "failed"
        task.error_code = "transfer_failed"
    elif task.expires_at <= datetime.utcnow():
        task.status = "failed"
        task.error_code = "task_expired"
    else:
        metadata = json.loads(payload.metadata_json or "{}")
        if (
            metadata.get("full_hash_verified") is not True
            or metadata.get("actual_hash") != task.content_hash
            or payload.bytes_transferred != task.size_bytes
        ):
            raise ValueError("distribution requires full-file hash evidence")
        task.status = (
            "publishing" if plan.request_id == task.seed_request_id else "completed"
        )
    await session.flush()


class DistributionPreflightError(RuntimeError):
    def __init__(self, assessment):
        super().__init__("no eligible VPS or distribution prerequisites unavailable")
        self.assessment = assessment


class DistributionService:
    def __init__(self, session, transfers):
        self.session = session
        self.transfers = transfers

    async def _manifest_access(self, task):
        manifest = await self.transfers.manifest_repo.get_by_content_hash(
            task.content_hash
        )
        if manifest is None or manifest.size_bytes != task.size_bytes:
            raise LookupError("distribution manifest is unavailable")
        for node_id in {task.source_node_id, task.primary_node_id, task.consumer_id}:
            await self.transfers._require_manifest_access(manifest, node_id)
        return manifest

    async def _nodes(self, node_id=None):
        query = select(NodeORM).order_by(NodeORM.node_id).limit(1001)
        if node_id:
            query = query.where(NodeORM.node_id == node_id)
        nodes = list((await self.session.execute(query)).scalars())
        if len(nodes) > 1000:
            raise RuntimeError("distribution selection scope exceeds 1000 nodes")
        return nodes

    async def _checks(self, node, *, manifest=None, size_bytes=32 * 1024 * 1024):
        """The same current evidence gates serve inspection, preview and creation."""
        now = datetime.utcnow()
        checks = [check("node", None if self.transfers.provider_selector.is_usable_node(node) else "node_unusable")]
        checks.append(check("credential", None if node.access_token_hash and not node.access_token_revoked_at else "credential_unavailable"))
        fresh = node.last_heartbeat_at and node.last_heartbeat_at > now - timedelta(seconds=settings.heartbeat.timeout_seconds)
        checks.append(check("heartbeat", None if fresh else "heartbeat_stale"))
        plane_service = self.transfers.data_plane_status_service
        authority_check = getattr(plane_service, "_has_data_plane_authority", None)
        bound = (
            await authority_check(node.node_id, now=now)
            if callable(authority_check)
            else await plane_service.repository.has_bound_network_identity(node.node_id, now=now)
        )
        checks.append(check("network", None if bound else "network_identity_unbound"))
        plane = None
        for key, gate in (("sender", plane_service.provider_gate), ("receiver", plane_service.consumer_gate)):
            if key == "sender" and (reason := node_egress_rejection(node)):
                checks.append(check(key, reason))
                continue
            try:
                result = await gate(node.node_id, **({"require_verified": False} if key == "sender" else {}))
                # Legacy compatibility is not evidence of a running service.
                if result is None:
                    checks.append(check(key, "provider_status_missing" if key == "sender" else "consumer_status_missing"))
                else:
                    checks.append(check(key))
                if key == "sender":
                    plane = result
            except DataPlaneStatusError as exc:
                checks.append(check(key, exc.code))
        checks.append(check("publication", None if plane and plane.promotion_status == "healthy" else (
            "publication_capability_unavailable" if plane else "publication_unconfirmed"
        )))
        checks.append(check("disk", disk_code(node, size_bytes)))
        if manifest is not None:
            try:
                await self.transfers._require_manifest_access(manifest, node.node_id)
                checks.append(check("file_access"))
            except TransferAuthorizationError:
                checks.append(check("file_access", "content_access_denied"))
        else:
            checks.append(check("file_access", "content_not_checked", state="unknown"))
        return checks

    async def readiness(self, node_id=None):
        nodes = await self._nodes(node_id)
        if node_id and not nodes:
            raise LookupError("node not found")
        rows = []
        for node in nodes:
            checks = await self._checks(node)
            base = {"node", "credential", "heartbeat", "network"}
            def passes(keys):
                return all(c["state"] == "passed" for c in checks if c["key"] in keys)
            rows.append({
                "node_id": node.node_id, "name": node.name,
                "last_heartbeat_at": node.last_heartbeat_at,
                "last_install_at": node.last_install_at,
                "installation": installation_diagnostic(node),
                "checks": checks,
                "can_receive": passes(base | {"receiver"}),
                "relay_base_ready": passes(base | {"sender", "receiver", "publication", "disk"}),
            })
        return {"checked_at": datetime.utcnow(), "nodes": rows, "file_access_checked": False}

    async def preview(self, payload):
        nodes = await self._nodes()
        by_id = {n.node_id: n for n in nodes}
        manifest = await self.transfers.manifest_repo.get_by_content_hash(payload.content_hash)
        blockers = []
        if payload.source_node_id == payload.consumer_id:
            blockers.append(check("participants", "same_source_destination"))
        if manifest is None:
            blockers.append(check("file", "manifest_missing"))
        elif not 0 < manifest.size_bytes <= 32 * 1024 * 1024:
            blockers.append(check("file", "file_size_unsupported"))
        size = manifest.size_bytes if manifest else 32 * 1024 * 1024
        participants = {}
        for role, node_id in (("source", payload.source_node_id), ("destination", payload.consumer_id)):
            node = by_id.get(node_id)
            if node is None:
                checks = [check("node", "node_missing")]
            else:
                all_checks = await self._checks(node, manifest=manifest, size_bytes=size)
                keys = {"node", "credential", "heartbeat", "network", "file_access", "sender" if role == "source" else "receiver"}
                checks = [c for c in all_checks if c["key"] in keys]
            if role == "source" and manifest is not None:
                inventories = await self.transfers.inventory_repo.list_available_for_content(payload.content_hash, limit=500)
                sources = await self.transfers.provider_selector.score_inventory(
                    [v for v in inventories if v.provider_id == node_id],
                )
                checks.append(check("inventory", None if sources else "source_inventory_unavailable"))
            participants[role] = {"node_id": node_id, "name": node.name if node else node_id, "checks": checks}
        pool_members = None
        if payload.resource_pool_id:
            pool_members = await self.transfers.provider_selector._enabled_resource_pool_member_ids(payload.resource_pool_id)
        candidates, eligible = [], []
        for node in nodes:
            scope_code = None
            if node.node_id in {payload.source_node_id, payload.consumer_id}:
                scope_code = "participant"
            elif node.node_id in payload.exclude_node_ids:
                scope_code = "excluded"
            elif pool_members is not None and node.node_id not in pool_members:
                scope_code = "outside_pool"
            checks = [check("scope", scope_code)] if scope_code else await self._checks(node, manifest=manifest, size_bytes=size)
            passed = all(c["state"] == "passed" for c in checks)
            candidates.append({"node_id": node.node_id, "name": node.name, "eligible": passed, "checks": checks})
            if passed:
                eligible.append(node)
        eligible.sort(key=lambda n: (-int(n.priority or 0), float(n.cpu_usage_pct if n.cpu_usage_pct is not None else 100), n.node_id))
        if not eligible:
            blockers.append(check("candidates", "no_eligible_candidates"))
        ready = not blockers and all(c["state"] == "passed" for row in participants.values() for c in row["checks"])
        return {
            "checked_at": datetime.utcnow(), "ready": ready,
            "size_bytes": manifest.size_bytes if manifest else None,
            "selected_node_id": eligible[0].node_id if ready else None,
            "eligible_node_ids": [n.node_id for n in eligible],
            "strategy": "priority_then_cpu_then_id_v1", "blockers": blockers,
            **participants, "candidates": candidates,
        }

    async def create(self, payload: DistributionCreate, *, actor_id: str):
        values = payload.model_dump()
        values["exclude_node_ids"] = sorted(set(payload.exclude_node_ids))
        fingerprint = hashlib.sha256(
            json.dumps(values, sort_keys=True).encode()
        ).hexdigest()
        existing = (
            await self.session.execute(
                select(DistributionTaskORM).where(
                    DistributionTaskORM.idempotency_key == payload.idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing:
            if (
                existing.payload_sha256 != fingerprint
                or existing.created_by != actor_id
            ):
                raise ValueError("idempotency key belongs to another distribution")
            await self._manifest_access(existing)
            return existing
        assessment = await self.preview(payload)
        if not assessment["ready"]:
            raise DistributionPreflightError(assessment)
        selected_id = assessment["selected_node_id"]
        suffix = uuid.uuid4().hex
        task = DistributionTaskORM(
            task_id="dist_" + suffix,
            idempotency_key=payload.idempotency_key,
            payload_sha256=fingerprint,
            created_by=actor_id,
            content_hash=payload.content_hash,
            size_bytes=assessment["size_bytes"],
            source_node_id=payload.source_node_id,
            consumer_id=payload.consumer_id,
            primary_node_id=selected_id,
            seed_request_id="dist_seed_" + suffix,
            delivery_request_id="dist_delivery_" + suffix,
            selection_json=json.dumps(
                {
                    "strategy": "priority_then_cpu_then_id_v1",
                    "eligible": assessment["eligible_node_ids"],
                    "rejected": [
                        {"node_id": row["node_id"], "reason": next(
                            c["code"] for c in row["checks"] if c["state"] == "blocked"
                        )}
                        for row in assessment["candidates"] if not row["eligible"]
                    ],
                }
            ),
            status="seeding",
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
        self.session.add(task)
        await self.session.flush()
        await self._request(task, seed=True)
        return task

    async def _request(self, task, *, seed):
        request_id = task.seed_request_id if seed else task.delivery_request_id
        await self.transfers.create_request(
            TransferRequestCreate(
                request_id=request_id,
                consumer_id=task.primary_node_id if seed else task.consumer_id,
                content_hash=task.content_hash,
                requested_length=task.size_bytes,
                max_parallelism=1,
                idempotency_key=request_id,
                expires_at=task.expires_at,
            ),
            auto_plan=False,
        )
        # Do not swallow planning failure: task creation/ack rolls back atomically.
        await self.transfers.create_download_plan(request_id)

    async def publications(self, node_id):
        rows = list(
            (
                await self.session.execute(
                    select(DistributionTaskORM)
                    .where(
                        DistributionTaskORM.primary_node_id == node_id,
                        DistributionTaskORM.status == "publishing",
                        DistributionTaskORM.expires_at > datetime.utcnow(),
                    )
                    .order_by(DistributionTaskORM.created_at)
                    .limit(10)
                )
            ).scalars()
        )
        result = []
        for row in rows:
            try:
                await self._manifest_access(row)
                await self.transfers.data_plane_status_service.provider_gate(
                    node_id, require_verified=False
                )
                await self.transfers.data_plane_status_service.consumer_gate(node_id)
            except (TransferAuthorizationError, DataPlaneStatusError, LookupError):
                continue
            result.append(
                {
                    "task_id": row.task_id,
                    "content_hash": row.content_hash,
                    "size_bytes": row.size_bytes,
                }
            )
        return result

    async def published(self, task_id, node_id):
        task = (
            await self.session.execute(
                select(DistributionTaskORM)
                .where(
                    DistributionTaskORM.task_id == task_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if task is None:
            raise LookupError("distribution not found")
        if task.primary_node_id != node_id:
            raise TransferAuthorizationError("publication belongs to another node")
        await self._manifest_access(task)
        if task.status in {"delivering", "completed"}:
            return task
        if task.status != "publishing" or task.expires_at <= datetime.utcnow():
            raise ValueError("distribution is not awaiting publication")
        plans = list(
            (
                await self.session.execute(
                    select(DownloadPlanORM).where(
                        DownloadPlanORM.request_id == task.seed_request_id,
                        DownloadPlanORM.status == "completed",
                    )
                )
            ).scalars()
        )
        if not plans:
            raise ValueError("source transfer has not completed")
        inventories = await self.transfers.inventory_repo.list_available_for_content(
            task.content_hash, limit=500
        )
        scored = await self.transfers.provider_selector.score_inventory(
            [v for v in inventories if v.provider_id == node_id]
        )
        if not scored:
            raise RuntimeError("published content has no verified current inventory")
        task.status = "delivering"
        await self.session.flush()
        await self._request(task, seed=False)
        return task
