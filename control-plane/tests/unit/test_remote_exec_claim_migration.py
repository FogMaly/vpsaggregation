"""Schema and downgrade-safety contracts for remote exec claim fields."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import DateTime, String

from app.core import db
from app.models.remote_exec import RemoteExecTaskORM


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260722_0037_remote_exec_claim_results.py"
)
ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
spec = importlib.util.spec_from_file_location("migration_20260722_0037", MIGRATION_PATH)
assert spec is not None and spec.loader is not None
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class _BatchOperations:
    def __init__(self) -> None:
        self.added = []
        self.dropped: list[str] = []
        self.altered: list[tuple[str, dict]] = []
        self.created_indexes: list[tuple[str, tuple[str, ...], bool]] = []
        self.dropped_indexes: list[str] = []

    def add_column(self, column) -> None:
        self.added.append(column)

    def drop_column(self, name: str) -> None:
        self.dropped.append(name)

    def alter_column(self, name: str, **kwargs) -> None:
        self.altered.append((name, kwargs))

    def create_index(
        self,
        name: str,
        columns: list[str],
        *,
        unique: bool,
    ) -> None:
        self.created_indexes.append((name, tuple(columns), unique))

    def drop_index(self, name: str) -> None:
        self.dropped_indexes.append(name)


class _BatchContext:
    def __init__(self, operations: _BatchOperations) -> None:
        self.operations = operations

    def __enter__(self) -> _BatchOperations:
        return self.operations

    def __exit__(self, *_args) -> None:
        return None


class RemoteExecClaimMigrationTests(unittest.TestCase):
    def test_revision_precedes_the_runtime_schema_head(self) -> None:
        self.assertEqual(migration.revision, "20260722_0037")
        self.assertEqual(migration.down_revision, "20260721_0036")
        script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
        self.assertEqual(set(script.get_heads()), set(db.EXPECTED_SCHEMA_REVISIONS))
        head = script.get_revision(next(iter(db.EXPECTED_SCHEMA_REVISIONS)))
        self.assertIsNotNone(head)
        current = head
        while current is not None and current.revision != migration.revision:
            self.assertIsInstance(current.down_revision, str)
            current = script.get_revision(current.down_revision)
        self.assertIsNotNone(current)
        self.assertEqual(current.revision, migration.revision)

    def test_upgrade_columns_match_the_orm_contract(self) -> None:
        operations = _BatchOperations()
        bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
        with (
            patch.object(
                migration.op,
                "batch_alter_table",
                return_value=_BatchContext(operations),
            ) as batch_alter_table,
            patch.object(migration.op, "get_bind", return_value=bind),
        ):
            migration.upgrade()

        batch_alter_table.assert_called_once_with("remote_exec_tasks")
        columns = {column.name: column for column in operations.added}
        self.assertEqual(
            set(columns),
            {"claim_token_hash", "claim_expires_at", "result_digest"},
        )
        for name, migration_column in columns.items():
            orm_column = RemoteExecTaskORM.__table__.c[name]
            self.assertEqual(migration_column.nullable, orm_column.nullable)
            self.assertIs(type(migration_column.type), type(orm_column.type))
            if isinstance(migration_column.type, String):
                self.assertEqual(migration_column.type.length, orm_column.type.length)
        self.assertIsInstance(columns["claim_expires_at"].type, DateTime)
        self.assertEqual(len(operations.altered), 1)
        altered_name, altered_options = operations.altered[0]
        self.assertEqual(altered_name, "created_by")
        self.assertEqual(altered_options["existing_type"].length, 64)
        self.assertEqual(altered_options["type_"].length, 128)
        self.assertFalse(altered_options["existing_nullable"])
        self.assertEqual(
            operations.created_indexes,
            [
                (
                    "ix_remote_exec_tasks_claim_expires_at",
                    ("claim_expires_at",),
                    False,
                )
            ],
        )
        self.assertIn(
            "ix_remote_exec_tasks_claim_expires_at",
            {index.name for index in RemoteExecTaskORM.__table__.indexes},
        )

    def test_postgresql_upgrade_reinstalls_audit_triggers(self) -> None:
        operations = _BatchOperations()
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        with (
            patch.object(
                migration.op,
                "batch_alter_table",
                return_value=_BatchContext(operations),
            ),
            patch.object(migration.op, "get_bind", return_value=bind),
            patch.object(migration.op, "execute") as execute,
        ):
            migration.upgrade()

        execute.assert_called_once_with(
            "SELECT public.security_audit_install_triggers()"
        )

    def test_downgrade_refuses_to_discard_claim_or_result_evidence(self) -> None:
        bind = MagicMock()
        bind.execute.side_effect = [
            SimpleNamespace(scalar=lambda: 0),
            SimpleNamespace(scalar=lambda: 1),
        ]
        with (
            patch.object(migration.op, "get_bind", return_value=bind),
            patch.object(migration.op, "batch_alter_table") as batch_alter_table,
            self.assertRaises(RuntimeError),
        ):
            migration.downgrade()

        batch_alter_table.assert_not_called()

    def test_downgrade_refuses_to_narrow_long_actor_identifiers(self) -> None:
        bind = MagicMock()
        bind.execute.side_effect = [
            SimpleNamespace(scalar=lambda: 1),
            SimpleNamespace(scalar=lambda: 0),
        ]
        with (
            patch.object(migration.op, "get_bind", return_value=bind),
            patch.object(migration.op, "batch_alter_table") as batch_alter_table,
            self.assertRaises(RuntimeError),
        ):
            migration.downgrade()

        batch_alter_table.assert_not_called()

    def test_unused_columns_can_be_downgraded(self) -> None:
        operations = _BatchOperations()
        bind = MagicMock()
        bind.dialect.name = "sqlite"
        bind.execute.side_effect = [
            SimpleNamespace(scalar=lambda: 0),
            SimpleNamespace(scalar=lambda: 0),
        ]
        with (
            patch.object(migration.op, "get_bind", return_value=bind),
            patch.object(
                migration.op,
                "batch_alter_table",
                return_value=_BatchContext(operations),
            ),
            patch.object(migration.op, "execute") as execute,
        ):
            migration.downgrade()

        self.assertEqual(
            operations.dropped,
            ["result_digest", "claim_expires_at", "claim_token_hash"],
        )
        self.assertEqual(
            operations.dropped_indexes,
            ["ix_remote_exec_tasks_claim_expires_at"],
        )
        self.assertEqual(len(operations.altered), 1)
        altered_name, altered_options = operations.altered[0]
        self.assertEqual(altered_name, "created_by")
        self.assertEqual(altered_options["existing_type"].length, 128)
        self.assertEqual(altered_options["type_"].length, 64)
        execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
