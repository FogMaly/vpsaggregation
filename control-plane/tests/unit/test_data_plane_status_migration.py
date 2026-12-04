from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "alembic" / "versions" / "20260722_0043_data_plane_status.py"


def load_migration():
    spec = importlib.util.spec_from_file_location("migration_0043_data_plane", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class DataPlaneStatusMigrationTests(unittest.TestCase):
    def test_sqlite_upgrade_backfills_fail_closed_and_clean_downgrade_works(self) -> None:
        migration = load_migration()
        self.assertEqual(migration.revision, "20260722_0043")
        self.assertEqual(migration.down_revision, "20260722_0042")

        with tempfile.TemporaryDirectory() as directory:
            engine = sa.create_engine(f"sqlite:///{Path(directory) / 'status.db'}")
            metadata = sa.MetaData()
            sa.Table(
                "nodes",
                metadata,
                sa.Column("node_id", sa.String(64), primary_key=True),
            )
            sa.Table(
                "provider_inventory",
                metadata,
                sa.Column("id", sa.Integer, primary_key=True),
                sa.Column("provider_id", sa.String(64)),
                sa.Column("content_hash", sa.String(128)),
                sa.Column("status", sa.String(32)),
                sa.Column("expires_at", sa.DateTime),
                sa.Column("updated_at", sa.DateTime),
            )
            metadata.create_all(engine)
            with engine.begin() as connection:
                connection.execute(
                    sa.text("INSERT INTO nodes(node_id) VALUES ('node-existing')")
                )
                connection.execute(
                    sa.text(
                        "INSERT INTO provider_inventory"
                        "(id, provider_id, content_hash, status, updated_at) VALUES "
                        "(1, 'node-existing', 'sha256:existing', "
                        "'available', CURRENT_TIMESTAMP)"
                    )
                )
                with Operations.context(MigrationContext.configure(connection)):
                    migration.upgrade()
                inspector = sa.inspect(connection)
                self.assertIn("node_data_plane_status", inspector.get_table_names())
                columns = {
                    item["name"]
                    for item in inspector.get_columns("provider_inventory")
                }
                self.assertTrue(
                    {
                        "unavailable_reason",
                        "unavailable_at",
                        "declared_sequence",
                        "declared_release_sha256",
                        "declared_process_id",
                        "declared_process_started_at_unix",
                    }.issubset(columns)
                )
                unique_constraints = {
                    item["name"]
                    for item in inspector.get_unique_constraints(
                        "provider_inventory"
                    )
                }
                self.assertIn(
                    "uq_provider_inventory_provider_content",
                    unique_constraints,
                )
                row = connection.execute(
                    sa.text(
                        "SELECT reported_up, provider_status, consumer_status "
                        "FROM node_data_plane_status WHERE node_id='node-existing'"
                    )
                ).one()
                self.assertFalse(bool(row.reported_up))
                self.assertEqual(row.provider_status, "disabled")
                self.assertEqual(row.consumer_status, "disabled")
                inventory = connection.execute(
                    sa.text(
                        "SELECT status, unavailable_reason "
                        "FROM provider_inventory WHERE id=1"
                    )
                ).one()
                self.assertEqual(inventory.status, "unavailable")
                self.assertEqual(
                    inventory.unavailable_reason,
                    "data_plane_migration_required",
                )
                with self.assertRaises(sa.exc.IntegrityError):
                    with connection.begin_nested():
                        connection.execute(
                            sa.text(
                                "UPDATE provider_inventory SET status='available' "
                                "WHERE id=1"
                            )
                        )
                with self.assertRaises(sa.exc.IntegrityError):
                    with connection.begin_nested():
                        connection.execute(
                            sa.text(
                                "INSERT INTO provider_inventory "
                                "(id, provider_id, content_hash, status, "
                                "updated_at) VALUES "
                                "(2, 'node-existing', 'sha256:existing', "
                                "'unavailable', CURRENT_TIMESTAMP)"
                            )
                        )

            with engine.begin() as connection:
                with Operations.context(MigrationContext.configure(connection)):
                    migration.downgrade()
                inspector = sa.inspect(connection)
                self.assertNotIn("node_data_plane_status", inspector.get_table_names())
                columns = {
                    item["name"]
                    for item in inspector.get_columns("provider_inventory")
                }
                self.assertNotIn("unavailable_reason", columns)
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
