"""Repair schemas created by pre-release enterprise migrations.

Revision ID: 20260719_0023
Revises: 20260719_0022
Create Date: 2026-07-19

This revision is intentionally conservative.  It is a no-op on a schema
created by the corrected migration chain, while repairing PostgreSQL schemas
that ran earlier forms of revisions 0011-0020.  Independently added indexes
and constraints are marked with PostgreSQL comments so downgrade can remove
only those objects.  The repaired Agent operation table and forward-only
cleanups (duplicate constraints and a VARCHAR widening) are never reversed,
because dropping them could discard data or restore redundant enforcement.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0023"
down_revision: str | None = "20260719_0022"
branch_labels = None
depends_on = None


TRANSIENT_TABLE_MARKER = "vpsaggregation:alembic:20260719_0023:repairing-table"
ADDED_INDEX_MARKER = "vpsaggregation:alembic:20260719_0023:added-index"
ADDED_CONSTRAINT_MARKER = "vpsaggregation:alembic:20260719_0023:added-constraint"


# These legacy migrations created both an anonymous UNIQUE constraint and the
# unique index represented by current ORM metadata.  The independent index is
# verified before its redundant constraint is removed.
REDUNDANT_UNIQUE_CONSTRAINTS = (
    ("agent_operations", "operation_id", "ix_agent_operations_operation_id"),
    ("lifecycle_mutations", "mutation_id", "ix_lifecycle_mutations_mutation_id"),
    ("network_enrollments", "enrollment_id", "ix_network_enrollments_enrollment_id"),
    ("network_identities", "identity_id", "ix_network_identities_identity_id"),
    ("network_links", "link_id", "ix_network_links_link_id"),
    (
        "network_path_transitions",
        "transition_id",
        "ix_network_path_transitions_transition_id",
    ),
    ("network_policies", "policy_id", "ix_network_policies_policy_id"),
    ("network_policy_audit", "audit_id", "ix_network_policy_audit_audit_id"),
    (
        "network_policy_deployments",
        "deployment_id",
        "ix_network_policy_deployments_deployment_id",
    ),
    ("network_probe_budgets", "budget_id", "ix_network_probe_budgets_budget_id"),
    ("network_probe_samples", "sample_id", "ix_network_probe_samples_sample_id"),
    ("network_probe_tasks", "task_id", "ix_network_probe_tasks_task_id"),
    (
        "network_route_mutations",
        "mutation_id",
        "ix_network_route_mutations_mutation_id",
    ),
    ("network_routes", "route_id", "ix_network_routes_route_id"),
    ("network_services", "service_id", "ix_network_services_service_id"),
    (
        "privileged_approval_requests",
        "approval_id",
        "ix_privileged_approval_requests_approval_id",
    ),
    ("relay_regions", "relay_id", "ix_relay_regions_relay_id"),
    (
        "security_audit_deliveries",
        "delivery_id",
        "ix_security_audit_deliveries_delivery_id",
    ),
    (
        "security_audit_entries",
        "audit_id",
        "ix_security_audit_entries_audit_id",
    ),
)


AGENT_OPERATION_INDEXES = (
    ("ix_agent_operations_operation_id", ("operation_id",), True),
    ("ix_agent_operations_agent_id", ("agent_id",), False),
    ("ix_agent_operations_kind", ("kind",), False),
    ("ix_agent_operations_state_requested", ("state", "requested_at"), False),
)


def _inspector(bind):
    # Inspector instances cache catalog reads, so use a fresh instance after
    # every DDL operation in this repair.
    return sa.inspect(bind)


def _schema(bind) -> str:
    return str(bind.execute(sa.text("SELECT current_schema()")).scalar_one())


def _quote(bind, identifier: str) -> str:
    return bind.dialect.identifier_preparer.quote(identifier)


def _qualified(bind, identifier: str) -> str:
    return f"{_quote(bind, _schema(bind))}.{_quote(bind, identifier)}"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _table_exists(bind, table_name: str) -> bool:
    return _inspector(bind).has_table(table_name)


def _index_comment(bind, index_name: str) -> str | None:
    return bind.execute(
        sa.text(
            "SELECT obj_description(c.oid, 'pg_class') "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema() AND c.relname = :name "
            "AND c.relkind = 'i'"
        ),
        {"name": index_name},
    ).scalar_one_or_none()


def _constraint_comment(bind, table_name: str, constraint_name: str) -> str | None:
    return bind.execute(
        sa.text(
            "SELECT obj_description(con.oid, 'pg_constraint') "
            "FROM pg_constraint con "
            "JOIN pg_class rel ON rel.oid = con.conrelid "
            "JOIN pg_namespace n ON n.oid = rel.relnamespace "
            "WHERE n.nspname = current_schema() AND rel.relname = :table_name "
            "AND con.conname = :constraint_name"
        ),
        {"table_name": table_name, "constraint_name": constraint_name},
    ).scalar_one_or_none()


def _mark_table(bind, table_name: str) -> None:
    op.execute(
        f"COMMENT ON TABLE {_qualified(bind, table_name)} IS {_literal(TRANSIENT_TABLE_MARKER)}"
    )


def _clear_table_marker(bind, table_name: str) -> None:
    op.execute(f"COMMENT ON TABLE {_qualified(bind, table_name)} IS NULL")


def _mark_index(bind, index_name: str) -> None:
    op.execute(
        f"COMMENT ON INDEX {_qualified(bind, index_name)} IS {_literal(ADDED_INDEX_MARKER)}"
    )


def _mark_constraint(bind, table_name: str, constraint_name: str) -> None:
    op.execute(
        f"COMMENT ON CONSTRAINT {_quote(bind, constraint_name)} "
        f"ON {_qualified(bind, table_name)} IS {_literal(ADDED_CONSTRAINT_MARKER)}"
    )


def _index_predicate(bind, index_name: str) -> str | None:
    return bind.execute(
        sa.text(
            "SELECT pg_get_expr(idx.indpred, idx.indrelid) "
            "FROM pg_index idx "
            "JOIN pg_class c ON c.oid = idx.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema() AND c.relname = :name"
        ),
        {"name": index_name},
    ).scalar_one_or_none()


def _normalized_predicate(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.lower().replace("::text", "").replace('"', "")
    return re.sub(r"[\s()]", "", normalized)


def _index(bind, table_name: str, index_name: str) -> dict | None:
    for item in _inspector(bind).get_indexes(table_name):
        if item.get("name") == index_name:
            return item
    return None


def _assert_index(
    bind,
    table_name: str,
    index_name: str,
    columns: Iterable[str],
    *,
    unique: bool,
    predicate: str | None = None,
) -> None:
    item = _index(bind, table_name, index_name)
    expected_columns = tuple(columns)
    actual_columns = tuple(item.get("column_names") or ()) if item else ()
    actual_predicate = _normalized_predicate(_index_predicate(bind, index_name)) if item else None
    expected_predicate = _normalized_predicate(predicate)
    if (
        item is None
        or bool(item.get("unique")) is not unique
        or actual_columns != expected_columns
        or actual_predicate != expected_predicate
    ):
        raise RuntimeError(
            f"Schema repair cannot replace incompatible index {index_name!r} on "
            f"{table_name!r}; expected columns={expected_columns}, unique={unique}, "
            f"predicate={expected_predicate!r}"
        )


def _ensure_index(
    bind,
    table_name: str,
    index_name: str,
    columns: Iterable[str],
    *,
    unique: bool = False,
    predicate: str | None = None,
) -> None:
    if _index(bind, table_name, index_name) is None:
        kwargs = {}
        if predicate is not None:
            kwargs["postgresql_where"] = sa.text(predicate)
        op.create_index(
            index_name,
            table_name,
            list(columns),
            unique=unique,
            **kwargs,
        )
        _mark_index(bind, index_name)
    _assert_index(
        bind,
        table_name,
        index_name,
        columns,
        unique=unique,
        predicate=predicate,
    )


def _duplicate_exists(bind, table_name: str, columns: Iterable[str]) -> bool:
    grouped = ", ".join(_quote(bind, column) for column in columns)
    statement = (
        f"SELECT 1 FROM {_qualified(bind, table_name)} "
        f"GROUP BY {grouped} HAVING count(*) > 1 LIMIT 1"
    )
    return bind.execute(sa.text(statement)).first() is not None


def _ensure_unique_constraint(
    bind,
    table_name: str,
    constraint_name: str,
    columns: Iterable[str],
) -> None:
    expected_columns = tuple(columns)
    constraints = _inspector(bind).get_unique_constraints(table_name)
    named = next((item for item in constraints if item.get("name") == constraint_name), None)
    if named is not None:
        if tuple(named.get("column_names") or ()) != expected_columns:
            raise RuntimeError(
                f"Schema repair found incompatible constraint {constraint_name!r} "
                f"on {table_name!r}"
            )
        return
    aliases = [
        item.get("name")
        for item in constraints
        if tuple(item.get("column_names") or ()) == expected_columns
    ]
    if aliases:
        raise RuntimeError(
            f"Schema repair found the expected columns for {constraint_name!r} under "
            f"unexpected constraint name(s): {aliases}"
        )
    if _duplicate_exists(bind, table_name, expected_columns):
        raise RuntimeError(
            f"Schema repair cannot create {constraint_name!r}: duplicate values exist "
            f"in {table_name}({', '.join(expected_columns)})"
        )
    op.create_unique_constraint(constraint_name, table_name, list(expected_columns))
    _mark_constraint(bind, table_name, constraint_name)


def _widen_network_identity_state(bind) -> None:
    columns = {item["name"]: item for item in _inspector(bind).get_columns("network_identities")}
    state = columns.get("state")
    if state is None:
        raise RuntimeError("Schema repair requires network_identities.state")
    length = getattr(state["type"], "length", None)
    if length == 24:
        return
    if length != 16:
        raise RuntimeError(
            "Schema repair only supports network_identities.state VARCHAR(16) or VARCHAR(24); "
            f"found {state['type']!s}"
        )
    op.alter_column(
        "network_identities",
        "state",
        existing_type=sa.String(length=16),
        type_=sa.String(length=24),
        existing_nullable=False,
        existing_server_default="bound",
    )


def _assert_agent_operation_columns(bind) -> None:
    expected = {
        "id": (sa.Integer, None, False),
        "operation_id": (sa.String, 64, False),
        "agent_id": (sa.String, 64, False),
        "kind": (sa.String, 32, False),
        "risk": (sa.String, 16, False),
        "target_id": (sa.String, 128, True),
        "parameters_json": (sa.Text, None, False),
        "reason": (sa.Text, None, False),
        "idempotency_key": (sa.String, 128, False),
        "state": (sa.String, 16, False),
        "requested_at": (sa.DateTime, None, False),
        "approved_by": (sa.String, 128, True),
        "approved_at": (sa.DateTime, None, True),
        "completed_at": (sa.DateTime, None, True),
        "result_json": (sa.Text, None, False),
        "error_code": (sa.String, 64, True),
    }
    actual = {item["name"]: item for item in _inspector(bind).get_columns("agent_operations")}
    if set(actual) != set(expected):
        raise RuntimeError(
            "Schema repair found incompatible agent_operations columns; "
            f"expected={sorted(expected)}, found={sorted(actual)}"
        )
    for name, (type_class, length, nullable) in expected.items():
        item = actual[name]
        actual_type = item["type"]
        if (
            not isinstance(actual_type, type_class)
            or (length is not None and getattr(actual_type, "length", None) != length)
            or bool(item["nullable"]) is not nullable
        ):
            raise RuntimeError(
                f"Schema repair found incompatible agent_operations.{name}: "
                f"type={actual_type!s}, nullable={item['nullable']}"
            )


def _ensure_agent_operations(bind) -> None:
    if not _table_exists(bind, "agent_operations"):
        op.create_table(
            "agent_operations",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("operation_id", sa.String(length=64), nullable=False),
            sa.Column("agent_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("risk", sa.String(length=16), nullable=False),
            sa.Column("target_id", sa.String(length=128), nullable=True),
            sa.Column("parameters_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("idempotency_key", sa.String(length=128), nullable=False),
            sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column("requested_at", sa.DateTime(), nullable=False),
            sa.Column("approved_by", sa.String(length=128), nullable=True),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("result_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("error_code", sa.String(length=64), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "agent_id",
                "idempotency_key",
                name="uq_agent_operation_idempotency",
            ),
        )
        _mark_table(bind, "agent_operations")
    _assert_agent_operation_columns(bind)
    _ensure_unique_constraint(
        bind,
        "agent_operations",
        "uq_agent_operation_idempotency",
        ("agent_id", "idempotency_key"),
    )
    for index_name, columns, unique in AGENT_OPERATION_INDEXES:
        _ensure_index(
            bind,
            "agent_operations",
            index_name,
            columns,
            unique=unique,
        )


def _referencing_foreign_keys(bind, table_name: str, column_name: str) -> list[dict]:
    return list(
        bind.execute(
            sa.text(
                "SELECT child_ns.nspname AS schema_name, child.relname AS table_name, "
                "fk.conname AS constraint_name, pg_get_constraintdef(fk.oid, true) AS definition, "
                "fk.convalidated AS validated, obj_description(fk.oid, 'pg_constraint') AS comment "
                "FROM pg_constraint fk "
                "JOIN pg_class parent ON parent.oid = fk.confrelid "
                "JOIN pg_namespace parent_ns ON parent_ns.oid = parent.relnamespace "
                "JOIN pg_class child ON child.oid = fk.conrelid "
                "JOIN pg_namespace child_ns ON child_ns.oid = child.relnamespace "
                "JOIN pg_attribute attr ON attr.attrelid = parent.oid "
                "AND attr.attname = :column_name "
                "WHERE fk.contype = 'f' AND parent_ns.nspname = current_schema() "
                "AND parent.relname = :table_name "
                "AND fk.confkey = ARRAY[attr.attnum]::smallint[]"
            ),
            {"table_name": table_name, "column_name": column_name},
        ).mappings()
    )


def _drop_foreign_keys(bind, foreign_keys: Iterable[dict]) -> None:
    for item in foreign_keys:
        qualified_table = (
            f"{_quote(bind, item['schema_name'])}.{_quote(bind, item['table_name'])}"
        )
        op.execute(
            f"ALTER TABLE {qualified_table} DROP CONSTRAINT "
            f"{_quote(bind, item['constraint_name'])}"
        )


def _restore_foreign_keys(bind, foreign_keys: Iterable[dict]) -> None:
    for item in foreign_keys:
        qualified_table = (
            f"{_quote(bind, item['schema_name'])}.{_quote(bind, item['table_name'])}"
        )
        definition = str(item["definition"])
        if not item["validated"] and "NOT VALID" not in definition.upper():
            definition += " NOT VALID"
        op.execute(
            f"ALTER TABLE {qualified_table} ADD CONSTRAINT "
            f"{_quote(bind, item['constraint_name'])} {definition}"
        )
        if item["comment"] is not None:
            op.execute(
                f"COMMENT ON CONSTRAINT {_quote(bind, item['constraint_name'])} "
                f"ON {qualified_table} IS {_literal(str(item['comment']))}"
            )


def _drop_redundant_unique_constraints(
    bind,
    table_name: str,
    column_name: str,
    independent_index: str,
) -> None:
    if not _table_exists(bind, table_name):
        return
    constraints = [
        item
        for item in _inspector(bind).get_unique_constraints(table_name)
        if tuple(item.get("column_names") or ()) == (column_name,)
    ]
    if not constraints:
        return
    _assert_index(
        bind,
        table_name,
        independent_index,
        (column_name,),
        unique=True,
    )
    foreign_keys = _referencing_foreign_keys(bind, table_name, column_name)
    _drop_foreign_keys(bind, foreign_keys)
    for item in constraints:
        constraint_name = item.get("name")
        if not constraint_name:
            raise RuntimeError(
                f"Schema repair cannot identify redundant UNIQUE on {table_name}.{column_name}"
            )
        op.drop_constraint(constraint_name, table_name, type_="unique")
    _restore_foreign_keys(bind, foreign_keys)


def upgrade() -> None:
    bind = op.get_bind()
    # The drift being repaired is PostgreSQL catalog state.  A fresh SQLite
    # chain already uses the corrected historical revisions, so 0023 remains a
    # no-op there rather than pretending to repair legacy SQLite objects.
    if bind.dialect.name != "postgresql":
        return

    for required_table in (
        "network_identities",
        "network_enrollments",
        "network_routes",
        "network_policies",
    ):
        if not _table_exists(bind, required_table):
            raise RuntimeError(f"Schema repair requires table {required_table!r}")

    _widen_network_identity_state(bind)
    _ensure_unique_constraint(
        bind,
        "network_enrollments",
        "uq_network_enrollment_provider_key",
        ("provider", "provider_key_id"),
    )
    _ensure_index(
        bind,
        "network_routes",
        "ix_network_routes_site_id",
        ("site_id",),
    )

    active_count = bind.execute(
        sa.text("SELECT count(*) FROM network_policies WHERE state = 'active'")
    ).scalar_one()
    if active_count > 1:
        raise RuntimeError(
            "Schema repair cannot create single-active policy index while multiple active "
            "network policies exist; resolve the policy state conflict first"
        )
    _ensure_index(
        bind,
        "network_policies",
        "uq_network_policies_single_active",
        ("state",),
        unique=True,
        predicate="state = 'active'",
    )
    agent_operations_was_missing = not _table_exists(bind, "agent_operations")
    _ensure_agent_operations(bind)

    for table_name, column_name, independent_index in REDUNDANT_UNIQUE_CONSTRAINTS:
        _drop_redundant_unique_constraints(
            bind,
            table_name,
            column_name,
            independent_index,
        )
    # Alembic autogenerate compares table comments.  Keep the marker only long
    # enough for this transaction's repair logic, then clear it after every
    # dependent operation has succeeded.  A fully transactional PostgreSQL
    # migration cannot leave a durable provenance marker without introducing
    # metadata drift, so downgrade deliberately retains this repaired table.
    if agent_operations_was_missing:
        _clear_table_marker(bind, "agent_operations")


def _drop_marked_index(bind, table_name: str, index_name: str) -> None:
    if not _table_exists(bind, table_name) or _index(bind, table_name, index_name) is None:
        return
    if _index_comment(bind, index_name) == ADDED_INDEX_MARKER:
        op.drop_index(index_name, table_name=table_name)


def _drop_marked_constraint(bind, table_name: str, constraint_name: str) -> None:
    if not _table_exists(bind, table_name):
        return
    if _constraint_comment(bind, table_name, constraint_name) == ADDED_CONSTRAINT_MARKER:
        op.drop_constraint(constraint_name, table_name, type_="unique")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    _drop_marked_index(
        bind,
        "network_policies",
        "uq_network_policies_single_active",
    )
    _drop_marked_index(bind, "network_routes", "ix_network_routes_site_id")
    _drop_marked_constraint(
        bind,
        "network_enrollments",
        "uq_network_enrollment_provider_key",
    )

    for index_name, _columns, _unique in reversed(AGENT_OPERATION_INDEXES):
        _drop_marked_index(bind, "agent_operations", index_name)
    _drop_marked_constraint(
        bind,
        "agent_operations",
        "uq_agent_operation_idempotency",
    )
