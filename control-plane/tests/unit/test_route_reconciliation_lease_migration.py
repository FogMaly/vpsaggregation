"""Route outbox lease schema must remain linear and ORM-compatible."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.models.network import NetworkRouteMutationORM


ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "alembic" / "versions" / "20260722_0039_route_reconciliation_leases.py"
spec = importlib.util.spec_from_file_location("migration_20260722_0039", PATH)
assert spec is not None and spec.loader is not None
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class _Batch:
    def __init__(self) -> None:
        self.columns = []
        self.indexes = []

    def add_column(self, column) -> None:
        self.columns.append(column)

    def create_index(self, name, columns, *, unique=False) -> None:
        self.indexes.append((name, tuple(columns), unique))


class _Context:
    def __init__(self, batch) -> None:
        self.batch = batch

    def __enter__(self):
        return self.batch

    def __exit__(self, *_args):
        return None


def test_revision_and_schema_contract() -> None:
    assert migration.revision == "20260722_0039"
    assert migration.down_revision == "20260722_0038"
    batch = _Batch()
    bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    with (
        patch.object(migration.op, "batch_alter_table", return_value=_Context(batch)),
        patch.object(migration.op, "get_bind", return_value=bind),
    ):
        migration.upgrade()
    assert {column.name for column in batch.columns} == {
        "lease_token",
        "lease_expires_at",
    }
    assert batch.indexes == [
        (
            "ix_network_route_mutations_reconcile_lease",
            ("status", "lease_expires_at", "updated_at"),
            False,
        )
    ]
    table = NetworkRouteMutationORM.__table__
    assert table.c.lease_token.type.length == 64
    assert table.c.lease_expires_at is not None
    assert any(
        index.name == "ix_network_route_mutations_reconcile_lease"
        for index in table.indexes
    )
