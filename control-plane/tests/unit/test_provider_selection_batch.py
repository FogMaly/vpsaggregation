"""Candidate batch reads preserve selection rules without N+1 node queries."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.enums import Direction, NodeStatus
from app.models.node import NodeORM
from app.repositories.node_repo import NodeRepository
from app.services.decision_service import DecisionService
from app.services.provider_selection_service import ProviderSelectionService


@pytest_asyncio.fixture
async def node_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(NodeORM.__table__.create)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await engine.dispose()


def _node(node_id: str, **values) -> NodeORM:
    return NodeORM(
        node_id=node_id,
        name=node_id,
        ip_address="192.0.2.1",
        region="TEST",
        **{
            "status": NodeStatus.HEALTHY,
            "free_bandwidth_mbps": 100.0,
            "rtt_ms": 10.0,
            "priority": 0,
            **values,
        },
    )


def _inventory(provider_id: str, **values) -> SimpleNamespace:
    return SimpleNamespace(**{
        "provider_id": provider_id,
        "status": "available",
        "expires_at": None,
        "cooldown_until": None,
        "current_load": 0.0,
        "max_bandwidth_mbps": None,
        "reputation_score": 1.0,
        "last_failure_at": None,
        "protocols": "http_range",
        "declared_release_sha256": "a" * 64,
        "declared_process_id": 123,
        "declared_process_started_at_unix": 1700000000,
        "declared_sequence": 1,
        **values,
    })


def _data_plane_repo(provider_ids, *, now: datetime) -> SimpleNamespace:
    statuses = {
        provider_id: SimpleNamespace(
            release_sha256="a" * 64,
            process_id=123,
            process_started_at_unix=1700000000,
            sequence=1,
            server_received_at=now,
            reported_up=True,
            provider_status="healthy",
            provider_verified_up=True,
        )
        for provider_id in provider_ids
    }
    return SimpleNamespace(
        get_many=AsyncMock(return_value=statuses),
        authorized_provider_ids=AsyncMock(return_value=set(provider_ids)),
    )


def _record_queries(session) -> list[str]:
    statements: list[str] = []

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(session.bind.sync_engine, "before_cursor_execute", record)
    return statements


@pytest.mark.asyncio
async def test_node_batch_deduplicates_ids_omits_missing_and_skips_empty(node_session):
    nodes = [_node("node-a"), _node("node-b"), _node("unrequested")]
    node_session.add_all(nodes)
    await node_session.flush()
    repository = NodeRepository(node_session)
    queries = _record_queries(node_session)

    result = await repository.get_many(iter(["node-b", "node-a", "node-a", "missing"]))

    assert result == {"node-a": nodes[0], "node-b": nodes[1]}
    assert len(queries) == 1
    assert await repository.get_many(iter([])) == {}
    assert len(queries) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate_count", [10, 500])
async def test_selection_node_query_count_is_constant(node_session, candidate_count):
    provider_ids = [f"provider-{index}" for index in range(candidate_count)]
    node_session.add_all(_node(provider_id) for provider_id in reversed(provider_ids))
    await node_session.flush()
    data_plane = _data_plane_repo(provider_ids, now=datetime.utcnow())
    service = ProviderSelectionService(NodeRepository(node_session), data_plane_repo=data_plane)
    queries = _record_queries(node_session)

    scored, rejected = await service.score_inventory_with_rejections(
        _inventory(provider_id) for provider_id in provider_ids
    )

    assert rejected == []
    assert [item.inventory.provider_id for item in scored] == provider_ids
    assert len(queries) == 1
    data_plane.get_many.assert_awaited_once_with(set(provider_ids))
    data_plane.authorized_provider_ids.assert_awaited_once_with(set(provider_ids))


@pytest.mark.asyncio
async def test_egress_policy_checks_even_ready_inventory(node_session):
    now = datetime.utcnow()
    relay = _node("mainland", priority=100, roles="data,ingress_only,relay", last_heartbeat_at=now)
    relay.region = "CN"
    nas = _node("nas", roles="storage,nas,consumer", last_heartbeat_at=now)
    overseas = _node("overseas", role="data", last_heartbeat_at=now)
    pending = _node("pending", role="data")
    node_session.add_all([relay, nas, overseas, pending])
    await node_session.flush()

    provider_ids = [relay.node_id, nas.node_id, overseas.node_id]
    data_plane = _data_plane_repo(provider_ids, now=now)
    selector = ProviderSelectionService(NodeRepository(node_session), data_plane_repo=data_plane)
    scored, rejected = await selector.score_inventory_with_rejections(map(_inventory, provider_ids))

    assert [result.node.node_id for result in scored] == ["overseas"]
    assert {result.node.node_id: result.reason_code for result in rejected} == {
        "mainland": "cn_egress_forbidden",
        "nas": "storage_egress_forbidden",
    }
    cutoff = now - timedelta(minutes=1)
    assert DecisionService._can_route(relay, Direction.INGRESS, cutoff)
    assert not DecisionService._can_route(relay, Direction.EGRESS, cutoff)
    assert DecisionService._can_route(overseas, Direction.EGRESS, cutoff)
    assert not DecisionService._can_route(pending, Direction.EGRESS, cutoff)


@pytest.mark.asyncio
async def test_batch_selection_matches_single_node_reads_for_scores_and_rejections(node_session):
    now = datetime.utcnow()
    inventories = [
        _inventory("tie-b"),
        _inventory("fast"),
        _inventory("tie-a"),
        _inventory("missing"),
        _inventory("disabled"),
        _inventory("expired", expires_at=now - timedelta(hours=1)),
        _inventory("cooldown", cooldown_until=now + timedelta(hours=1)),
        _inventory("excluded"),
        _inventory("no-storage-authority"),
        _inventory("stale-status"),
        _inventory("old-generation", declared_release_sha256="b" * 64),
        _inventory("wrong-protocol", protocols="bitswap"),
    ]
    nodes = [
        _node(item.provider_id)
        for item in reversed(inventories)
        if item.provider_id != "missing"
    ]
    nodes_by_id = {node.node_id: node for node in nodes}
    nodes_by_id["disabled"].status = NodeStatus.DISABLED
    nodes_by_id["fast"].free_bandwidth_mbps = 900
    node_session.add_all(nodes)
    await node_session.flush()
    provider_ids = {item.provider_id for item in inventories}
    data_plane = _data_plane_repo(provider_ids, now=now)
    data_plane.authorized_provider_ids.return_value.remove("no-storage-authority")
    data_plane.get_many.return_value["stale-status"].server_received_at = now - timedelta(days=1)

    class SingleNodeReadReference(NodeRepository):
        async def get_many(self, node_ids):
            result = {}
            for node_id in node_ids:
                node = await self.get_by_node_id(node_id)
                if node is not None:
                    result[node_id] = node
            return result

    options = {
        "exclude_provider_ids": {"excluded"},
        "constraints": {"required_protocols": ["http_range"]},
    }
    service = ProviderSelectionService(NodeRepository(node_session), data_plane_repo=data_plane)
    reference = ProviderSelectionService(SingleNodeReadReference(node_session), data_plane_repo=data_plane)

    actual = await service.score_inventory_with_rejections(iter(inventories), **options)
    expected = await reference.score_inventory_with_rejections(inventories, **options)

    assert actual == expected
    assert [item.inventory.provider_id for item in actual[0]] == ["fast", "tie-b", "tie-a"]
    assert [(item.inventory.provider_id, item.reason_code) for item in actual[1]] == [
        ("missing", "node_missing"),
        ("disabled", "node_unusable"),
        ("expired", "inventory_expired"),
        ("cooldown", "provider_cooldown"),
        ("excluded", "request_excluded"),
        ("no-storage-authority", "provider_storage_authority_missing"),
        ("stale-status", "provider_data_plane_stale"),
        ("old-generation", "provider_inventory_generation_mismatch"),
        ("wrong-protocol", "protocol_mismatch"),
    ]
