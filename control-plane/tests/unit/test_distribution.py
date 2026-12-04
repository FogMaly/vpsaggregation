from datetime import datetime, timedelta
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.publication import publish_verified_file
from app.agent.provider_server import PublicationCatalog
from app.core.enums import NodeStatus
from app.models.distribution import DistributionCreate, DistributionTaskORM
from app.models.node import NodeORM
from app.models.transfer import DownloadPlanORM
from app.services.data_plane_status_service import DataPlaneStatusError
from app.services.distribution_service import (
    DistributionService,
    reconcile_distribution_failures,
    record_stage_result,
    task_source,
)
from app.services.file_access_service import TransferAuthorizationError


def test_publication_exports_only_verified_content_and_is_idempotent(tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    data = b"real source bytes" * 1024
    content = "sha256:" + hashlib.sha256(data).hexdigest()
    (downloads / content.replace(":", "_")).write_bytes(data)
    (downloads / "incomplete.part").write_bytes(b"unverified")
    (downloads / "other-user-file").write_bytes(b"not authorized for export")
    target = publish_verified_file(downloads, state, content, len(data))
    assert target.read_bytes() == data
    assert publish_verified_file(downloads, state, content, len(data)) == target
    catalog = PublicationCatalog(shared, state / "published")
    catalog.refresh()
    assert set(catalog.records) == {content}
    assert not list((state / "publication-staging").iterdir())


@pytest.mark.parametrize(
    "invalid", ["corrupt", "truncated", "symlink", "directory", "oversize", "path"]
)
def test_publication_rejects_untrusted_or_incomplete_content(tmp_path, invalid):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    data = b"good bytes"
    content = "sha256:" + hashlib.sha256(data).hexdigest()
    file = downloads / content.replace(":", "_")
    file.write_bytes(data)
    size = len(data)
    if invalid == "corrupt":
        file.write_bytes(b"evil bytes")
    if invalid == "truncated":
        file.write_bytes(b"good")
    if invalid == "symlink":
        file.unlink()
        outside = tmp_path / "outside"
        outside.write_bytes(data)
        file.symlink_to(outside)
    if invalid == "directory":
        file.unlink()
        file.mkdir()
    if invalid == "oversize":
        size = 32 * 1024 * 1024 + 1
    if invalid == "path":
        content = "../outside"
    with pytest.raises((ValueError, OSError)):
        publish_verified_file(downloads, state, content, size)
    assert not (state / "published").exists() or not list(
        (state / "published").iterdir()
    )


@pytest_asyncio.fixture
async def distribution_service():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for table in [
            NodeORM.__table__,
            DistributionTaskORM.__table__,
            DownloadPlanORM.__table__,
        ]:
            await conn.run_sync(table.create)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        for name in ["source", "vps-a", "vps-b", "nas"]:
            session.add(
                NodeORM(
                    node_id=name,
                    name=name,
                    ip_address="192.0.2.1",
                    region="TEST",
                    status=NodeStatus.HEALTHY,
                    access_token_hash=hashlib.sha256(name.encode()).hexdigest(),
                    last_heartbeat_at=datetime.utcnow(),
                    priority=0,
                    cpu_usage_pct=10,
                    disk_total_gb=20,
                    disk_used_pct=10,
                )
            )
        await session.flush()
        content = "sha256:" + "a" * 64
        manifest = SimpleNamespace(content_hash=content, size_bytes=1024)

        async def provider_gate(node_id, **kw):
            return SimpleNamespace(promotion_status="healthy")

        async def score(rows, **kw):
            return rows

        transfers = SimpleNamespace(
            manifest_repo=SimpleNamespace(
                get_by_content_hash=AsyncMock(return_value=manifest)
            ),
            inventory_repo=SimpleNamespace(
                list_available_for_content=AsyncMock(
                    return_value=[SimpleNamespace(provider_id="source")]
                )
            ),
            _require_manifest_access=AsyncMock(),
            data_plane_status_service=SimpleNamespace(
                repository=SimpleNamespace(has_bound_network_identity=AsyncMock(return_value=True)),
                consumer_gate=AsyncMock(return_value=SimpleNamespace(consumer_status="healthy")),
                provider_gate=AsyncMock(side_effect=provider_gate),
            ),
            provider_selector=SimpleNamespace(
                score_inventory=AsyncMock(side_effect=score),
                is_usable_node=lambda n: n.status == NodeStatus.HEALTHY,
                _enabled_resource_pool_member_ids=AsyncMock(return_value={"vps-b"}),
            ),
            create_request=AsyncMock(),
            create_download_plan=AsyncMock(),
        )
        yield DistributionService(session, transfers)
    await engine.dispose()


def payload(key="one", **kw):
    return DistributionCreate(
        source_node_id="source",
        consumer_id="nas",
        content_hash="sha256:" + "a" * 64,
        idempotency_key=key,
        **kw
    )


@pytest.mark.asyncio
async def test_each_task_selects_primary_without_existing_candidate_inventory(
    distribution_service,
):
    s = distribution_service
    first = await s.create(payload(), actor_id="owner")
    assert first.primary_node_id == "vps-a"
    second = await s.create(
        payload("two", exclude_node_ids=[first.primary_node_id]), actor_id="owner"
    )
    assert second.primary_node_id == "vps-b"
    assert await s.create(payload(), actor_id="owner") is first
    assert s.transfers.create_download_plan.await_count == 2
    with pytest.raises(ValueError):
        await s.create(payload(exclude_node_ids=["vps-a"]), actor_id="owner")
    with pytest.raises(ValueError):
        await s.create(payload(), actor_id="another-admin")


@pytest.mark.asyncio
async def test_selection_obeys_pool_access_and_authoritative_gates(
    distribution_service,
):
    s = distribution_service
    task = await s.create(payload(resource_pool_id="test-pool"), actor_id="owner")
    assert task.primary_node_id == "vps-b"
    s.transfers.data_plane_status_service.provider_gate.side_effect = (
        DataPlaneStatusError("provider_storage_authority_missing")
    )
    with pytest.raises(RuntimeError, match="no eligible VPS"):
        await s.create(payload("denied"), actor_id="owner")


@pytest.mark.asyncio
async def test_only_bound_task_can_override_source_policy(distribution_service):
    s = distribution_service
    task = await s.create(payload(), actor_id="owner")
    request = SimpleNamespace(
        request_id=task.seed_request_id,
        consumer_id="vps-a",
        content_hash=task.content_hash,
        requested_offset=0,
        requested_length=task.size_bytes,
        max_parallelism=1,
    )
    assert await task_source(s.session, request) == "source"
    request.consumer_id = "nas"
    with pytest.raises(RuntimeError):
        await task_source(s.session, request)
    request.request_id = "dist_seed_forged"
    with pytest.raises(RuntimeError):
        await task_source(s.session, request)
    request.request_id = "ordinary"
    assert await task_source(s.session, request) is None


@pytest.mark.asyncio
async def test_publication_requires_hash_receipt_identity_and_inventory(
    distribution_service,
):
    s = distribution_service
    task = await s.create(payload(), actor_id="owner")
    plan = DownloadPlanORM(
        plan_id="seed-plan",
        request_id=task.seed_request_id,
        consumer_id="vps-a",
        content_hash=task.content_hash,
        selected_providers_json="[]",
        status="completed",
        total_bytes=1024,
        requested_length=1024,
    )
    s.session.add(plan)
    await s.session.flush()
    receipt = SimpleNamespace(
        success=True,
        bytes_transferred=1024,
        metadata_json=json.dumps(
            {"actual_hash": task.content_hash, "full_hash_verified": False}
        ),
    )
    with pytest.raises(ValueError):
        await record_stage_result(s.session, plan, receipt)
    assert task.status == "seeding"
    receipt.metadata_json = json.dumps(
        {"actual_hash": task.content_hash, "full_hash_verified": True}
    )
    await record_stage_result(s.session, plan, receipt)
    assert task.status == "publishing"
    assert len(await s.publications("vps-a")) == 1
    assert await s.publications("vps-b") == []
    with pytest.raises(TransferAuthorizationError):
        await s.published(task.task_id, "vps-b")
    with pytest.raises(RuntimeError):
        await s.published(task.task_id, "vps-a")
    s.transfers.inventory_repo.list_available_for_content.return_value = [
        SimpleNamespace(provider_id="vps-a")
    ]
    await s.published(task.task_id, "vps-a")
    assert task.status == "delivering"
    calls = s.transfers.create_download_plan.await_count
    await s.published(task.task_id, "vps-a")
    assert s.transfers.create_download_plan.await_count == calls
    plan.request_id = task.delivery_request_id
    await record_stage_result(s.session, plan, receipt)
    assert task.status == "completed"


@pytest.mark.asyncio
async def test_expired_or_revoked_task_cannot_publish(distribution_service):
    s = distribution_service
    task = await s.create(payload(), actor_id="owner")
    task.status = "publishing"
    s.transfers._require_manifest_access.side_effect = TransferAuthorizationError()
    assert await s.publications("vps-a") == []
    with pytest.raises(TransferAuthorizationError):
        await s.published(task.task_id, "vps-a")
    s.transfers._require_manifest_access.side_effect = None
    task.expires_at = datetime.utcnow() - timedelta(seconds=1)
    assert await s.publications("vps-a") == []
    with pytest.raises(ValueError):
        await s.published(task.task_id, "vps-a")
    assert await reconcile_distribution_failures(s.session) == 1
    assert task.status == "failed" and task.error_code == "task_expired"
    assert await reconcile_distribution_failures(s.session) == 0


@pytest.mark.asyncio
async def test_cancelled_hop_fails_task_without_creating_a_second_plan(
    distribution_service,
):
    s = distribution_service
    task = await s.create(payload(), actor_id="owner")
    s.session.add(
        DownloadPlanORM(
            plan_id="cancelled-plan",
            request_id=task.seed_request_id,
            consumer_id="vps-a",
            content_hash=task.content_hash,
            selected_providers_json="[]",
            status="cancelled",
        )
    )
    await s.session.flush()
    assert await reconcile_distribution_failures(s.session) == 1
    assert task.status == "failed" and task.error_code == "hop_unavailable"
    assert s.transfers.create_download_plan.await_count == 1


@pytest.mark.asyncio
async def test_preview_is_read_only_and_matches_creation(distribution_service):
    from sqlalchemy import func, select
    s = distribution_service
    preview = await s.preview(payload())
    assert preview['ready'] and preview['selected_node_id'] == 'vps-a'
    assert preview['eligible_node_ids'] == ['vps-a', 'vps-b']
    assert (await s.session.execute(select(func.count()).select_from(DistributionTaskORM))).scalar() == 0
    s.transfers.create_request.assert_not_awaited()
    task = await s.create(payload(), actor_id='owner')
    assert task.primary_node_id == preview['selected_node_id']


@pytest.mark.asyncio
@pytest.mark.parametrize('problem', ['revoked', 'heartbeat', 'network', 'disk', 'publication', 'receiver', 'access'])
async def test_all_candidate_failures_explained_and_rechecked(distribution_service, problem):
    from sqlalchemy import select
    from app.services.distribution_service import DistributionPreflightError
    s = distribution_service
    assert (await s.preview(payload()))['ready']
    for name in ['vps-a', 'vps-b']:
        node = (await s.session.execute(select(NodeORM).where(NodeORM.node_id == name))).scalar_one()
        if problem == 'revoked': node.access_token_revoked_at = datetime.utcnow()
        if problem == 'heartbeat': node.last_heartbeat_at = datetime.utcnow() - timedelta(days=1)
        if problem == 'disk': node.disk_total_gb = -1
    if problem == 'network':
        s.transfers.data_plane_status_service.repository.has_bound_network_identity.side_effect = lambda node_id, **kw: node_id not in {'vps-a', 'vps-b'}
    if problem == 'publication':
        s.transfers.data_plane_status_service.provider_gate.side_effect = None
        s.transfers.data_plane_status_service.provider_gate.return_value = SimpleNamespace(promotion_status='disabled')
    if problem == 'receiver':
        async def receiver(node_id, **kw):
            if node_id.startswith('vps-'): raise DataPlaneStatusError('consumer_status_stale')
            return SimpleNamespace(consumer_status='healthy')
        s.transfers.data_plane_status_service.consumer_gate.side_effect = receiver
    if problem == 'access':
        async def access(manifest, node_id):
            if node_id.startswith('vps-'): raise TransferAuthorizationError()
        s.transfers._require_manifest_access.side_effect = access
    report = await s.preview(payload())
    assert not report['ready'] and report['selected_node_id'] is None
    assert not report['eligible_node_ids']
    codes = {'revoked': 'credential_unavailable', 'heartbeat': 'heartbeat_stale', 'network': 'network_identity_unbound', 'disk': 'disk_capacity_unknown', 'publication': 'publication_capability_unavailable', 'receiver': 'consumer_status_stale', 'access': 'content_access_denied'}
    for row in report['candidates']:
        if row['node_id'].startswith('vps-'):
            blocked = [c for c in row['checks'] if c['state'] == 'blocked']
            assert codes[problem] in {c['code'] for c in blocked}
            assert all(c['next_step'] for c in blocked)
    with pytest.raises(DistributionPreflightError) as exc:
        await s.create(payload(), actor_id='owner')
    assert exc.value.assessment['ready'] is False
    s.transfers.create_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_readiness_does_not_claim_file_or_nas_acceptance(distribution_service):
    s = distribution_service
    report = await s.readiness('nas')
    row = report['nodes'][0]
    assert report['file_access_checked'] is False
    assert row['can_receive'] is True
    assert row['installation']['state'] == 'unknown'
    assert next(c for c in row['checks'] if c['key'] == 'file_access')['state'] == 'unknown'
    s.transfers._require_manifest_access.assert_not_awaited()
    with pytest.raises(LookupError): await s.readiness('missing')


@pytest.mark.asyncio
async def test_preflight_missing_file_participants_inventory_and_scope(distribution_service):
    s = distribution_service
    s.transfers.manifest_repo.get_by_content_hash.return_value = None
    report = await s.preview(payload())
    assert not report['ready']
    assert 'manifest_missing' in {c['code'] for c in report['blockers']}
    s.transfers.manifest_repo.get_by_content_hash.return_value = SimpleNamespace(size_bytes=1024)
    s.transfers.provider_selector.score_inventory.return_value = []
    s.transfers.provider_selector.score_inventory.side_effect = None
    report = await s.preview(payload(resource_pool_id='pool', exclude_node_ids=['vps-b']))
    assert not report['ready']
    assert 'source_inventory_unavailable' in {c['code'] for c in report['source']['checks']}
    candidate = {c['node_id']: c for c in report['candidates']}
    assert candidate['vps-a']['checks'][0]['code'] == 'outside_pool'
    assert candidate['vps-b']['checks'][0]['code'] == 'excluded'


@pytest.mark.asyncio
async def test_distribution_console_api_auth_errors_and_safe_progress(distribution_service):
    import httpx
    from fastapi import FastAPI
    from app.api.routes.distributions import router, service
    from app.core.auth import AdminPrincipal, get_authenticated_admin_principal
    from app.core.rbac import permissions_for_role
    s = distribution_service
    app = FastAPI()
    app.include_router(router, prefix='/api')
    app.dependency_overrides[service] = lambda: s
    principal = AdminPrincipal(actor_id='owner', auth_method='oidc', role='platform_admin', permissions=permissions_for_role('platform_admin'), mfa=True, step_up=True)
    app.dependency_overrides[get_authenticated_admin_principal] = lambda: principal
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/distributions/preview', json=payload().model_dump(exclude={'idempotency_key'}))
        assert response.status_code == 200 and response.json()['ready']
        response = await client.post('/api/distributions', json=payload().model_dump())
        assert response.status_code == 201, response.text
        task = response.json()
        s.session.add(DownloadPlanORM(plan_id='plan-console', request_id=task['seed_request_id'], consumer_id='vps-a', content_hash=task['content_hash'], selected_providers_json='secret-provider-token', auth_tokens_json='secret-signed-token', status='running', progress_bytes=512, total_bytes=1024))
        await s.session.flush()
        response = await client.get('/api/distributions/' + task['task_id'] + '/progress')
        assert response.status_code == 200
        assert response.json()['hops'][0]['progress_bytes'] == 512
        assert response.json()['hops'][1]['status'] == 'pending'
        assert 'secret-' not in response.text and 'auth_tokens' not in response.text
        assert len((await client.get('/api/distributions?limit=1')).json()) == 1
        assert (await client.get('/api/distributions?offset=1')).json() == []
        assert (await client.get('/api/distributions?limit=1001')).status_code == 422
        assert (await client.get('/api/distributions/readiness?node_id=missing')).status_code == 404
        s.transfers.data_plane_status_service.provider_gate.side_effect = DataPlaneStatusError('provider_status_stale')
        response = await client.post('/api/distributions', json=payload('stale').model_dump())
        assert response.status_code == 409
        assert response.json()['detail']['code'] == 'distribution_not_ready'
        # Read-only users can inspect but not create; file diagnostics require storage read.
        principal = AdminPrincipal(actor_id='auditor', auth_method='oidc', role='auditor', permissions=permissions_for_role('auditor'))
        assert (await client.get('/api/distributions/readiness')).status_code == 200
        assert (await client.post('/api/distributions', json=payload('forbidden').model_dump())).status_code == 403
        principal = AdminPrincipal(actor_id='operator', auth_method='oidc', role='network_operator', permissions=permissions_for_role('network_operator'))
        assert (await client.post('/api/distributions/preview', json=payload().model_dump(exclude={'idempotency_key'}))).status_code == 403
        app.dependency_overrides.pop(get_authenticated_admin_principal)
        assert (await client.get('/api/distributions/readiness')).status_code in {401, 403}


def test_installation_diagnostic_never_echoes_untrusted_messages():
    from app.services.distribution_diagnostics import installation_diagnostic, disk_code
    node = SimpleNamespace(last_install_status='failed', last_install_message='credential=do-not-leak')
    assert 'do-not-leak' not in json.dumps(installation_diagnostic(node))
    node.last_install_message = 'Linux isolated Overlay setup failed: abandoned owned paths cleanup'
    assert '目录清理失败' in installation_diagnostic(node)['message']
    for total, used in [(float('inf'), 1), (10, float('nan')), (0, 0), (10, -1), (10, 101)]:
        assert disk_code(SimpleNamespace(disk_total_gb=total, disk_used_pct=used), 1024) == 'disk_capacity_unknown'
