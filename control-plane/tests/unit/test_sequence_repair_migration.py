"""Contracts for PostgreSQL owned-sequence repair revision 0027."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260719_0027_repair_owned_sequences.py"
)
spec = importlib.util.spec_from_file_location("migration_20260719_0027", MIGRATION_PATH)
assert spec is not None and spec.loader is not None
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def _result(value):
    result = MagicMock()
    result.scalar_one.return_value = value
    return result


class SequenceRepairMigrationTests(unittest.TestCase):
    def test_revision_and_table_contract(self) -> None:
        self.assertEqual(migration.revision, "20260719_0027")
        self.assertEqual(migration.down_revision, "20260719_0026")
        self.assertEqual(
            migration.SEQUENCE_TABLES,
            ("admin_accounts", "iam_bootstrap_state"),
        )

    def test_sqlite_upgrade_is_a_no_op(self) -> None:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
        with patch.object(migration.op, "get_bind", return_value=bind):
            migration.upgrade()

    def test_nonempty_table_sets_owned_sequence_to_max_as_called(self) -> None:
        bind = MagicMock()
        bind.dialect.identifier_preparer.quote.side_effect = lambda value: f'"{value}"'
        bind.execute.side_effect = [_result("public.account_id_seq"), _result(7), _result(7)]

        migration._align_owned_sequence(bind, "public", "admin_accounts")

        self.assertEqual(bind.execute.call_count, 3)
        statement = str(bind.execute.call_args_list[2].args[0])
        parameters = bind.execute.call_args_list[2].args[1]
        self.assertIn("setval", statement)
        self.assertTrue(statement.endswith(", true)"))
        self.assertEqual(parameters["sequence_name"], "public.account_id_seq")
        self.assertEqual(parameters["sequence_value"], 7)

    def test_empty_table_preserves_first_sequence_value(self) -> None:
        bind = MagicMock()
        bind.dialect.identifier_preparer.quote.side_effect = lambda value: f'"{value}"'
        bind.execute.side_effect = [
            _result("public.bootstrap_id_seq"),
            _result(None),
            _result(1),
            _result(1),
        ]

        migration._align_owned_sequence(bind, "public", "iam_bootstrap_state")

        statement = str(bind.execute.call_args_list[3].args[0])
        parameters = bind.execute.call_args_list[3].args[1]
        self.assertTrue(statement.endswith(", false)"))
        self.assertEqual(parameters["sequence_value"], 1)

    def test_missing_owned_sequence_fails_closed(self) -> None:
        bind = MagicMock()
        bind.dialect.identifier_preparer.quote.side_effect = lambda value: value
        bind.execute.return_value = _result(None)

        with self.assertRaisesRegex(RuntimeError, "requires an owned sequence"):
            migration._align_owned_sequence(bind, "public", "admin_accounts")

    def test_downgrade_does_not_reintroduce_drift(self) -> None:
        with patch.object(migration.op, "execute") as execute:
            migration.downgrade()
        execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
