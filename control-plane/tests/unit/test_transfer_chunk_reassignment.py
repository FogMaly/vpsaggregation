from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.transfer_events import TransferEventBus
from app.models.transfer import DownloadPlanResponse, TransferChunkProgressCreate
from app.services.transfer_service import TransferService

_PROVIDERS = json.dumps(
    [
        {"provider_id": provider_id, "endpoint_candidates": [{"url": f"https://{provider_id}.test/file"}]}
        for provider_id in ("provider-a", "provider-b", "provider-c")
    ]
)


def _plan(now: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        status="running",
        claimed_by="worker-a",
        lease_expires_at=now + timedelta(minutes=10),
        requested_length=40,
        request_id="request-a",
        selected_providers_json=_PROVIDERS,
    )


def _chunk(now: datetime, **overrides) -> SimpleNamespace:
    values = {
        "id": 1,
        "chunk_id": "chunk-a",
        "plan_id": "plan-a",
        "ordinal": 0,
        "offset": 0,
        "length": 10,
        "sha256": "a" * 64,
        "provider_id": "provider-a",
        "alternate_provider_ids_json": '["provider-b"]',
        "status": "pending",
        "bytes_completed": 0,
        "attempt_count": 0,
        "max_attempts": 3,
        "error_code": None,
        "error_message": None,
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "completed_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _service(plan, chunk) -> TransferService:
    async def update_progress(chunk_id, *, previous_bytes, values):
        return SimpleNamespace(**{**chunk.__dict__, **values})

    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        update_by_plan_id=AsyncMock(),
    )
    service.chunk_repo = SimpleNamespace(
        get_by_chunk_id=AsyncMock(return_value=chunk),
        update_progress=AsyncMock(side_effect=update_progress),
        progress_for_plan=AsyncMock(return_value=(10, 1, 4)),
    )
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())
    return service


def _progress(provider_id: str, **overrides) -> TransferChunkProgressCreate:
    values = {
        "worker_id": "worker-a",
        "bytes_completed": 10,
        "status": "completed",
        "attempt_scope": "chunk",
        "attempt_id": f"attempt-{provider_id}-0001",
        "provider_id": provider_id,
        "endpoint_candidate_index": 0,
    }
    values.update(overrides)
    return TransferChunkProgressCreate(**values)


@pytest.mark.asyncio
async def test_alternate_provider_may_complete_a_chunk_it_was_not_assigned() -> None:
    now = datetime.utcnow()
    service = _service(_plan(now), _chunk(now))

    result = await service.update_chunk_progress("plan-a", "chunk-a", _progress("provider-b"))

    assert result.status == "completed"
    assert result.provider_id == "provider-b"
    # The planned assignee stays a candidate, so its late reports still validate.
    assert json.loads(result.alternate_provider_ids_json) == ["provider-a"]


@pytest.mark.asyncio
async def test_provider_outside_the_chunk_candidates_is_rejected() -> None:
    now = datetime.utcnow()
    # provider-c is part of the plan but not planned for this chunk.
    service = _service(_plan(now), _chunk(now))

    with pytest.raises(ValueError, match="not planned for this chunk"):
        await service.update_chunk_progress("plan-a", "chunk-a", _progress("provider-c"))
    service.chunk_repo.update_progress.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_reassigned_attempt_keeps_the_planned_assignee() -> None:
    now = datetime.utcnow()
    service = _service(_plan(now), _chunk(now))

    result = await service.update_chunk_progress(
        "plan-a",
        "chunk-a",
        _progress(
            "provider-b",
            bytes_completed=0,
            status="failed",
            attempt_scope="provider",
            error_code="timeout",
        ),
    )

    values = service.chunk_repo.update_progress.await_args.kwargs["values"]
    assert result.status == "pending"
    assert values["attempt_count"] == 1
    assert "provider_id" not in values
    assert "alternate_provider_ids_json" not in values


@pytest.mark.asyncio
async def test_failed_assignee_still_rotates_to_the_next_alternate() -> None:
    now = datetime.utcnow()
    service = _service(_plan(now), _chunk(now))

    await service.update_chunk_progress(
        "plan-a",
        "chunk-a",
        _progress(
            "provider-a",
            bytes_completed=0,
            status="failed",
            attempt_scope="provider",
            error_code="timeout",
        ),
    )

    values = service.chunk_repo.update_progress.await_args.kwargs["values"]
    assert values["provider_id"] == "provider-b"
    assert json.loads(values["alternate_provider_ids_json"]) == ["provider-a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["endpoint", "provider"])
async def test_late_failure_on_a_completed_chunk_is_ignored(scope: str) -> None:
    now = datetime.utcnow()
    chunk = _chunk(
        now,
        status="completed",
        bytes_completed=10,
        provider_id="provider-b",
        alternate_provider_ids_json='["provider-a"]',
        completed_at=now,
    )
    service = _service(_plan(now), chunk)

    result = await service.update_chunk_progress(
        "plan-a",
        "chunk-a",
        _progress(
            "provider-a",
            bytes_completed=0,
            status="failed",
            attempt_scope=scope,
            error_code="timeout",
        ),
    )

    assert result.status == "completed"
    assert result.provider_id == "provider-b"
    service.chunk_repo.update_progress.assert_not_awaited()


@pytest.mark.asyncio
async def test_completed_chunk_still_rejects_other_changes() -> None:
    now = datetime.utcnow()
    chunk = _chunk(now, status="completed", bytes_completed=10, completed_at=now)
    service = _service(_plan(now), chunk)

    with pytest.raises(ValueError, match="cannot be changed"):
        await service.update_chunk_progress(
            "plan-a",
            "chunk-a",
            _progress("provider-a", bytes_completed=5, status="in_progress"),
        )


def test_claimed_plan_advertises_chunk_reassignment() -> None:
    now = datetime.utcnow()
    plan = SimpleNamespace(
        id=1,
        plan_id="plan-a",
        request_id="request-a",
        consumer_id="consumer-a",
        content_hash="sha256:" + "a" * 64,
        selected_providers_json=_PROVIDERS,
        created_at=now,
        updated_at=now,
    )
    assert DownloadPlanResponse.model_validate(plan).model_dump()["chunk_reassignment"] is True


@pytest.mark.asyncio
async def test_chunk_progress_events_are_coalesced_per_plan_with_a_trailing_event() -> None:
    bus = TransferEventBus()
    queue = bus.acquire("admin")

    for _ in range(5):
        bus.notify_coalesced("chunk_progress", "plan-a", interval_seconds=0.2)
    bus.notify_coalesced("chunk_progress", "plan-b", interval_seconds=0.2)
    immediate = [queue.get_nowait() for _ in range(queue.qsize())]
    assert [(event.kind, event.entity_id) for event in immediate] == [
        ("chunk_progress", "plan-a"),
        ("chunk_progress", "plan-b"),
    ]

    trailing = await asyncio.wait_for(queue.get(), timeout=2)
    assert (trailing.kind, trailing.entity_id) == ("chunk_progress", "plan-a")
    await asyncio.sleep(0.3)
    assert queue.empty()


@pytest.mark.asyncio
async def test_coalesced_events_are_skipped_without_subscribers() -> None:
    bus = TransferEventBus()
    bus.notify_coalesced("chunk_progress", "plan-a", interval_seconds=0.2)
    assert bus._coalesced_last == {}


@pytest.mark.asyncio
async def test_batch_chunk_progress_updates_multiple_chunks_in_one_plan_lock() -> None:
    from app.models.transfer import TransferChunkProgressBatchCreate, TransferChunkProgressBatchItem

    now = datetime.utcnow()
    chunk_a = _chunk(now, status="pending", bytes_completed=0)
    clen = chunk_a.length
    chunk_b = SimpleNamespace(**{**vars(chunk_a), "id": 2, "chunk_id": "chunk-b", "ordinal": 1, "offset": clen})
    plan = _plan(now)
    plan.requested_length = clen * 2
    plan.consumer_id = "consumer-a"
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        update_by_plan_id=AsyncMock(),
    )
    service.chunk_repo = SimpleNamespace(
        list_for_plan=AsyncMock(return_value=[chunk_a, chunk_b]),
        update_progress=AsyncMock(
            side_effect=[
                SimpleNamespace(**{**vars(chunk_a), "status": "completed", "bytes_completed": clen}),
                SimpleNamespace(**{**vars(chunk_b), "status": "completed", "bytes_completed": clen}),
            ]
        ),
        progress_for_plan=AsyncMock(return_value=(clen * 2, 2, 2)),
    )
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())
    service._require_plan_manifest_access = AsyncMock()

    result = await service.update_chunk_progress_batch(
        "plan-a",
        TransferChunkProgressBatchCreate(
            items=[
                TransferChunkProgressBatchItem(
                    chunk_id="chunk-a",
                    worker_id="worker-a",
                    bytes_completed=clen,
                    status="completed",
                    attempt_scope="chunk",
                    attempt_id="attempt-batch-0001",
                    provider_id="provider-a",
                    endpoint_candidate_index=0,
                ),
                TransferChunkProgressBatchItem(
                    chunk_id="chunk-b",
                    worker_id="worker-a",
                    bytes_completed=clen,
                    status="completed",
                    attempt_scope="chunk",
                    attempt_id="attempt-batch-0002",
                    provider_id="provider-b",
                    endpoint_candidate_index=0,
                ),
            ]
        ),
        expected_consumer_id="consumer-a",
    )
    assert result.updated == 2
    assert result.progress_bytes == clen * 2
    service.plan_repo.get_by_plan_id_for_update.assert_awaited_once()
    service.chunk_repo.progress_for_plan.assert_awaited_once()
    service.plan_repo.update_by_plan_id.assert_awaited_once()
