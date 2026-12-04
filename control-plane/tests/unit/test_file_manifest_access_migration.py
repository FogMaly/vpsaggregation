"""Schema-head and migration contracts for file-manifest access policy."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import String, Text

from app.core import db
from app.core.release import SCHEMA_REVISION
from app.models.file import FileManifestORM


ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = ROOT / "alembic" / "versions" / "20260722_0038_file_manifest_access.py"
spec = importlib.util.spec_from_file_location("migration_20260722_0038", MIGRATION_PATH)
assert spec is not None and spec.loader is not None
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class _Batch:
    def __init__(self) -> None:
        self.added = []

    def add_column(self, column) -> None:
        self.added.append(column)


class _Context:
    def __init__(self, batch: _Batch) -> None:
        self.batch = batch

    def __enter__(self) -> _Batch:
        return self.batch

    def __exit__(self, *_args) -> None:
        return None


def test_file_manifest_access_revision_precedes_single_runtime_head() -> None:
    assert migration.revision == "20260722_0038"
    assert migration.down_revision == "20260722_0037"
    assert db.EXPECTED_SCHEMA_REVISIONS == frozenset({SCHEMA_REVISION})
    script = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    assert script.get_heads() == [SCHEMA_REVISION]


def test_upgrade_adds_non_null_owner_domain_acl_and_posture_with_safe_backfill() -> None:
    batch = _Batch()
    statements = []
    bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    with (
        patch.object(migration.op, "batch_alter_table", return_value=_Context(batch)),
        patch.object(migration.op, "execute", side_effect=statements.append),
        patch.object(migration.op, "get_bind", return_value=bind),
    ):
        migration.upgrade()

    columns = {column.name: column for column in batch.added}
    assert set(columns) == {
        "owner_principal",
        "trust_domain",
        "allowed_principals_json",
        "required_posture_json",
    }
    assert isinstance(columns["owner_principal"].type, String)
    assert columns["owner_principal"].type.length == 320
    assert isinstance(columns["trust_domain"].type, String)
    assert columns["trust_domain"].type.length == 253
    assert isinstance(columns["allowed_principals_json"].type, Text)
    assert isinstance(columns["required_posture_json"].type, Text)
    assert all(column.nullable is False for column in columns.values())
    sql = str(statements[0])
    assert "NULLIF(trim(created_by), '')" in sql
    assert "allowed_principals_json = '[]'" in sql
    assert "required_posture_json = '{}'" in sql


def test_downgrade_refuses_to_discard_policy_from_any_manifest() -> None:
    result = MagicMock()
    result.scalar.return_value = 1
    bind = SimpleNamespace(
        dialect=SimpleNamespace(name="sqlite"),
        execute=MagicMock(return_value=result),
    )
    with patch.object(migration.op, "get_bind", return_value=bind):
        with pytest.raises(RuntimeError, match="refusing to discard"):
            migration.downgrade()


def test_orm_columns_match_migration_contract() -> None:
    table = FileManifestORM.__table__.c
    assert table.owner_principal.type.length == 320 and not table.owner_principal.nullable
    assert table.trust_domain.type.length == 253 and not table.trust_domain.nullable
    assert not table.allowed_principals_json.nullable
    assert not table.required_posture_json.nullable
