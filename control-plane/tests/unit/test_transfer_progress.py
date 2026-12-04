from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

from app.models.transfer import TransferChunkProgressCreate
from app.services.transfer_service import TransferService


def service_without_repositories() -> TransferService:
    return object.__new__(TransferService)


def chunk(**overrides):
    values = {
        "provider_id": "provider-a",
        "alternate_provider_ids_json": json.dumps(["provider-b", "provider-c"]),
        "attempt_count": 0,
        "max_attempts": 3,
        "bytes_completed": 1024,
        "started_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_retryable_failure_rotates_provider_and_preserves_checkpoint() -> None:
    payload = TransferChunkProgressCreate(
        worker_id="worker-a",
        bytes_completed=0,
        status="failed",
        attempt_scope="provider",
        attempt_id="attempt-provider-a-0001",
        provider_id="provider-a",
        error_code="connection_reset",
    )

    values = service_without_repositories()._chunk_progress_values(chunk(), payload, datetime.utcnow())

    assert values["status"] == "pending"
    assert values["bytes_completed"] == 1024
    assert values["provider_id"] == "provider-b"
    assert json.loads(values["alternate_provider_ids_json"]) == ["provider-c", "provider-a"]
    assert values["attempt_count"] == 1


def test_failure_becomes_terminal_at_retry_budget() -> None:
    payload = TransferChunkProgressCreate(
        worker_id="worker-a",
        bytes_completed=0,
        status="failed",
        attempt_scope="provider",
        attempt_id="attempt-provider-a-0002",
        provider_id="provider-a",
    )

    values = service_without_repositories()._chunk_progress_values(
        chunk(attempt_count=2, max_attempts=3, bytes_completed=0),
        payload,
        datetime.utcnow(),
    )

    assert values["status"] == "failed"
    assert values["attempt_count"] == 3
    assert "provider_id" not in values


def test_completed_chunk_records_completion_time() -> None:
    now = datetime.utcnow()
    payload = TransferChunkProgressCreate(
        worker_id="worker-a",
        bytes_completed=4096,
        status="completed",
        attempt_scope="chunk",
        attempt_id="attempt-provider-a-0003",
        provider_id="provider-a",
        endpoint_candidate_index=0,
    )

    values = service_without_repositories()._chunk_progress_values(
        chunk(bytes_completed=2048),
        payload,
        now,
    )

    assert values["status"] == "completed"
    assert values["completed_at"] == now
