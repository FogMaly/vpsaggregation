"""PostgreSQL evidence for transfer-plan lifecycle races.

Row locks and partial unique indexes are no-ops or differ on SQLite, so these
run against a freshly migrated PostgreSQL database (VPSAGG_TEST_DATABASE_URL).
Authorization and Provider selection are stubbed; the lifecycle state the
tests assert on is the real repository/service code.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.routes import transfers as transfer_routes
from app.api.routes.transfers import get_transfer_service
from app.core.principal import NodePrincipal
from app.models.file import FileManifestORM
from app.models.transfer import DownloadPlanORM, TransferPlanClaimCreate, TransferRequestORM
from app.services.transfer_service import PlanRetryBudgetExhausted
from tests.postgresql_database import migrated_test_database

CONSUMER = "fs-test-consumer"


def _test_database_url() -> str:
    raw_url = os.environ.get("VPSAGG_TEST_DATABASE_URL", "").strip()
    if not raw_url:
        pytest.skip("set VPSAGG_TEST_DATABASE_URL to run transfer lifecycle PostgreSQL tests")
    return raw_url


@pytest_asyncio.fixture
async def sessions():
    async with migrated_test_database(_test_database_url()) as engine:
        yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)


def _service(session: AsyncSession, *, plan_delay: float = 0.0):
    """A real TransferService with authorization and Provider choice stubbed."""
    service = get_transfer_service(session)
    service._require_manifest_access = AsyncMock()
    service._require_consumer_data_plane = AsyncMock()
    service._require_plan_data_plane = AsyncMock()
    service._require_plan_manifest_access = AsyncMock(return_value=SimpleNamespace(file_name=None))
    service._plan_target_folder = AsyncMock(return_value=None)

    async def create_plan(request, exclude_provider_ids=None):
        # Widen the race window between reading the request and inserting.
        await asyncio.sleep(plan_delay)
        plan = await service.plan_repo.create(
            plan_id=f"plan_{uuid4().hex[:16]}",
            request_id=request.request_id,
            consumer_id=request.consumer_id,
            content_hash=request.content_hash,
            selected_providers_json="[]",
            chunks_json="[]",
            auth_tokens_json="{}",
            status="active",
            expires_at=datetime.utcnow() + timedelta(minutes=5),
        )
        await service.request_repo.update_by_request_id(request.request_id, {"status": "planned"})
        return SimpleNamespace(plan_id=plan.plan_id)

    service._create_download_plan_for_request = create_plan
    return service


async def _seed(sessions, *, request_status: str = "pending", plans: list[dict] | None = None) -> tuple[str, str]:
    content_hash = f"sha256:{uuid4().hex}{uuid4().hex}"
    request_id = f"req_{uuid4().hex[:16]}"
    async with sessions() as session:
        session.add(FileManifestORM(content_hash=content_hash, size_bytes=1024, file_name="x.bin"))
        session.add(TransferRequestORM(
            request_id=request_id, consumer_id=CONSUMER, content_hash=content_hash, status=request_status,
        ))
        for values in plans or []:
            session.add(DownloadPlanORM(
                plan_id=f"plan_{uuid4().hex[:16]}",
                request_id=request_id,
                consumer_id=CONSUMER,
                content_hash=content_hash,
                selected_providers_json="[]",
                **values,
            ))
        await session.commit()
    return request_id, content_hash


async def _plans(sessions, request_id: str) -> list[DownloadPlanORM]:
    async with sessions() as session:
        result = await session.execute(
            select(DownloadPlanORM).where(DownloadPlanORM.request_id == request_id).order_by(DownloadPlanORM.id)
        )
        return list(result.scalars().all())


async def _request_status(sessions, request_id: str) -> str:
    async with sessions() as session:
        return await session.scalar(
            select(TransferRequestORM.status).where(TransferRequestORM.request_id == request_id)
        )


@pytest.mark.database
@pytest.mark.asyncio
async def test_concurrent_planners_create_one_plan(sessions) -> None:
    request_id, _ = await _seed(sessions)

    async def plan_once():
        async with sessions() as session:
            service = _service(session, plan_delay=0.3)
            plan = await service.create_download_plan(request_id)
            await session.commit()
            return plan.plan_id

    first, second = await asyncio.gather(plan_once(), plan_once())

    plans = await _plans(sessions, request_id)
    assert len(plans) == 1
    assert first == second == plans[0].plan_id
    assert await _request_status(sessions, request_id) == "planned"


@pytest.mark.database
@pytest.mark.asyncio
async def test_database_rejects_a_second_live_plan(sessions) -> None:
    now = datetime.utcnow()
    request_id, content_hash = await _seed(
        sessions, request_status="planned", plans=[{"status": "active", "expires_at": now + timedelta(minutes=5)}]
    )
    async with sessions() as session:
        session.add(DownloadPlanORM(
            plan_id=f"plan_{uuid4().hex[:16]}", request_id=request_id, consumer_id=CONSUMER,
            content_hash=content_hash, selected_providers_json="[]", status="running",
        ))
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.database
@pytest.mark.asyncio
async def test_request_stranded_by_expired_plan_is_planned_again(sessions) -> None:
    past = datetime.utcnow() - timedelta(days=1)
    request_id, content_hash = await _seed(
        sessions, request_status="planned", plans=[{"status": "active", "expires_at": past}]
    )
    stale_plan_id = (await _plans(sessions, request_id))[0].plan_id

    async with sessions() as session:
        result = await _service(session).plan_pending_requests(content_hash=content_hash)
        await session.commit()

    plans = await _plans(sessions, request_id)
    assert result["planned"] == [plans[-1].plan_id]
    assert {plan.plan_id: plan.status for plan in plans} == {
        stale_plan_id: "expired",
        plans[-1].plan_id: "active",
    }
    assert await _request_status(sessions, request_id) == "planned"


@pytest.mark.database
@pytest.mark.asyncio
async def test_live_or_paused_plans_are_not_treated_as_stranded(sessions) -> None:
    now = datetime.utcnow()
    live_id, live_hash = await _seed(
        sessions, request_status="planned", plans=[{"status": "running", "expires_at": now + timedelta(minutes=5)}]
    )
    paused_id, paused_hash = await _seed(
        sessions, request_status="planned", plans=[{"status": "paused", "expires_at": now - timedelta(days=1)}]
    )
    async with sessions() as session:
        service = _service(session)
        assert (await service.plan_pending_requests(content_hash=live_hash))["planned"] == []
        assert (await service.plan_pending_requests(content_hash=paused_hash))["planned"] == []
        await session.commit()
    assert len(await _plans(sessions, live_id)) == 1
    assert len(await _plans(sessions, paused_id)) == 1


@pytest.mark.database
@pytest.mark.asyncio
async def test_exhausted_claim_is_persisted_before_409(sessions) -> None:
    now = datetime.utcnow()
    request_id, _ = await _seed(
        sessions,
        request_status="planned",
        plans=[{
            "status": "running",
            "claimed_by": "worker-a",
            "lease_expires_at": now - timedelta(seconds=5),
            "attempt_count": 3,
            "max_attempts": 3,
            "expires_at": now + timedelta(minutes=5),
        }],
    )
    plan_id = (await _plans(sessions, request_id))[0].plan_id

    async with sessions() as session:
        service = _service(session)
        service.get_plan = AsyncMock(return_value=SimpleNamespace(consumer_id=CONSUMER))
        with pytest.raises(HTTPException) as raised:
            await transfer_routes.claim_plan(
                plan_id,
                TransferPlanClaimCreate(worker_id="worker-a"),
                principal=NodePrincipal(node_id=CONSUMER),
                service=service,
            )
        assert raised.value.status_code == 409
        # What get_db does for any raised HTTP error.
        await session.rollback()

    plans = await _plans(sessions, request_id)
    assert plans[0].status == "failed"
    assert plans[0].claimed_by is None
    assert await _request_status(sessions, request_id) == "pending"


@pytest.mark.database
@pytest.mark.asyncio
async def test_exhaustion_does_not_reopen_a_completed_request(sessions) -> None:
    now = datetime.utcnow()
    request_id, _ = await _seed(
        sessions,
        request_status="completed",
        plans=[{
            "status": "active",
            "attempt_count": 3,
            "max_attempts": 3,
            "expires_at": now + timedelta(minutes=5),
        }],
    )
    plan_id = (await _plans(sessions, request_id))[0].plan_id
    async with sessions() as session:
        with pytest.raises(PlanRetryBudgetExhausted):
            await _service(session).claim_plan(plan_id, worker_id="worker-a")
        await session.commit()
    assert await _request_status(sessions, request_id) == "completed"


@pytest.mark.database
@pytest.mark.asyncio
async def test_late_failure_does_not_replan_completed_or_live_request(sessions) -> None:
    now = datetime.utcnow()
    completed_id, _ = await _seed(sessions, request_status="completed", plans=[{"status": "failed"}])
    live_id, _ = await _seed(
        sessions,
        request_status="planned",
        plans=[{"status": "failed"}, {"status": "active", "expires_at": now + timedelta(minutes=5)}],
    )
    for request_id in (completed_id, live_id):
        failed_plan = (await _plans(sessions, request_id))[0]
        async with sessions() as session:
            service = _service(session)
            # The failure branch of create_report returns the request to the
            # planner first; a completed request must stay completed.
            await service._mark_request_pending(request_id)
            retried = await service._retry_after_failed_plan(failed_plan, failed_provider_ids=set())
            await session.commit()
        assert retried is None

    assert await _request_status(sessions, completed_id) == "completed"
    assert len(await _plans(sessions, completed_id)) == 1
    assert len(await _plans(sessions, live_id)) == 2


@pytest.mark.database
@pytest.mark.asyncio
async def test_failure_without_live_plan_is_replanned_once(sessions) -> None:
    request_id, _ = await _seed(sessions, request_status="planned", plans=[{"status": "failed"}])
    failed_plan = (await _plans(sessions, request_id))[0]
    async with sessions() as session:
        service = _service(session)
        await service._mark_request_pending(request_id)
        first = await service._retry_after_failed_plan(failed_plan, failed_provider_ids=set())
        second = await service._retry_after_failed_plan(failed_plan, failed_provider_ids=set())
        await session.commit()
    assert first is not None and second is None
    async with sessions() as session:
        live = await session.scalar(
            select(func.count()).select_from(DownloadPlanORM).where(
                DownloadPlanORM.request_id == request_id, DownloadPlanORM.status == "active"
            )
        )
    assert live == 1
