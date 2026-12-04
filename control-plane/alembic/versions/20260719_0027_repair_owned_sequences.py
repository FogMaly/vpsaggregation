"""Repair PostgreSQL sequences drifted behind imported primary keys.

Revision ID: 20260719_0027
Revises: 20260719_0026
Create Date: 2026-07-19

Production snapshots can contain rows copied with explicit IDs while their
owned sequences retain ``is_called = false``.  The next default INSERT then
reuses an existing primary key.  This revision aligns the affected sequences
under table locks without assuming their generated names.
"""
from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0027"
down_revision: str | None = "20260719_0026"
branch_labels = None
depends_on = None


SEQUENCE_TABLES = ("admin_accounts", "iam_bootstrap_state")


def _qualified(bind: Any, schema_name: str, table_name: str) -> str:
    quote = bind.dialect.identifier_preparer.quote
    return f"{quote(schema_name)}.{quote(table_name)}"


def _align_owned_sequence(bind: Any, schema_name: str, table_name: str) -> None:
    qualified_table = _qualified(bind, schema_name, table_name)
    sequence_name = bind.execute(
        sa.text(
            "SELECT pg_catalog.pg_get_serial_sequence(:qualified_table, 'id')"
        ),
        {"qualified_table": qualified_table},
    ).scalar_one()
    if not sequence_name:
        raise RuntimeError(
            f"sequence repair requires an owned sequence for {qualified_table}.id"
        )

    maximum_id = bind.execute(
        sa.text(f"SELECT max(id) FROM {qualified_table}")
    ).scalar_one()
    if maximum_id is not None:
        bind.execute(
            sa.text(
                "SELECT pg_catalog.setval("
                "pg_catalog.to_regclass(:sequence_name), :sequence_value, true)"
            ),
            {
                "sequence_name": sequence_name,
                "sequence_value": int(maximum_id),
            },
        )
        return

    minimum_value = bind.execute(
        sa.text(
            "SELECT seqmin FROM pg_catalog.pg_sequence "
            "WHERE seqrelid = pg_catalog.to_regclass(:sequence_name)"
        ),
        {"sequence_name": sequence_name},
    ).scalar_one()
    bind.execute(
        sa.text(
            "SELECT pg_catalog.setval("
            "pg_catalog.to_regclass(:sequence_name), :sequence_value, false)"
        ),
        {
            "sequence_name": sequence_name,
            "sequence_value": int(minimum_value),
        },
    )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    schema_name = str(
        bind.execute(sa.text("SELECT current_schema()"))
        .scalar_one()
    )
    qualified_tables = ", ".join(
        _qualified(bind, schema_name, table_name)
        for table_name in SEQUENCE_TABLES
    )
    # Prevent a default INSERT from racing between max(id) and setval().
    bind.execute(
        sa.text(
            f"LOCK TABLE {qualified_tables} IN SHARE ROW EXCLUSIVE MODE"
        )
    )
    for table_name in SEQUENCE_TABLES:
        _align_owned_sequence(bind, schema_name, table_name)


def downgrade() -> None:
    # Rolling back a revision marker must not put a sequence behind table data.
    pass
