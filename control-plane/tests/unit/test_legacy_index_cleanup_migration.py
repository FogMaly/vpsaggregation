"""Contracts for the forward-only legacy-index cleanup migration."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import call, patch

from app.core import db


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260719_0025_remove_legacy_compatibility_indexes.py"
)
spec = importlib.util.spec_from_file_location("migration_20260719_0025", MIGRATION_PATH)
assert spec is not None and spec.loader is not None
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class LegacyIndexCleanupMigrationTests(unittest.TestCase):
    def test_cleanup_targets_the_exact_legacy_bootstrap_indexes(self) -> None:
        self.assertEqual(migration.revision, "20260719_0025")
        self.assertEqual(migration.down_revision, "20260719_0024")
        self.assertEqual(migration.LEGACY_INDEXES, db.LEGACY_COMPATIBILITY_INDEXES)
        self.assertEqual(len(migration.LEGACY_INDEXES), 10)

    def test_upgrade_drops_every_index_idempotently(self) -> None:
        with patch.object(migration.op, "drop_index") as drop_index:
            migration.upgrade()

        self.assertEqual(
            drop_index.call_args_list,
            [call(index_name, if_exists=True) for index_name in migration.LEGACY_INDEXES],
        )

    def test_downgrade_does_not_recreate_redundant_indexes(self) -> None:
        with patch.object(migration.op, "create_index") as create_index:
            migration.downgrade()

        create_index.assert_not_called()


if __name__ == "__main__":
    unittest.main()
