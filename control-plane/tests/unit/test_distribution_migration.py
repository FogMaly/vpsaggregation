"""Exercise upgrade and evidence-preserving downgrade against real tables."""

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.models.distribution import DistributionTaskORM


def test_distribution_migration_roundtrip_preserves_nonempty_evidence():
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/20261016_0050_distribution_tasks.py"
    )
    spec = importlib.util.spec_from_file_location("distribution_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        with patch.object(
            module, "op", Operations(MigrationContext.configure(connection))
        ):
            module.upgrade()
            assert "distribution_tasks" in inspect(connection).get_table_names()
            module.downgrade()
            assert "distribution_tasks" not in inspect(connection).get_table_names()
            module.upgrade()
            connection.execute(
                DistributionTaskORM.__table__.insert().values(
                    task_id="dist_test",
                    idempotency_key="test",
                    payload_sha256="a" * 64,
                    created_by="test-owner",
                    content_hash="sha256:" + "b" * 64,
                    size_bytes=1,
                    source_node_id="source",
                    consumer_id="nas",
                    primary_node_id="vps",
                    seed_request_id="seed",
                    delivery_request_id="delivery",
                    selection_json="{}",
                    status="completed",
                    expires_at=datetime.utcnow() + timedelta(hours=1),
                )
            )
            with pytest.raises(RuntimeError, match="refusing to discard"):
                module.downgrade()
            assert (
                connection.scalar(text("SELECT count(*) FROM distribution_tasks")) == 1
            )
    engine.dispose()
