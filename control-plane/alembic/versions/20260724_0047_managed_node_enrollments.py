"""Enroll already controlled nodes without delivering their node credential.

Revision ID: 20260724_0047
Revises: 20260723_0046
Create Date: 2026-07-24
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260724_0047"
down_revision: str | None = "20260723_0046"
branch_labels = None
depends_on = None


ACTIVE_STATES = (
    "issued",
    "claimed",
    "approved",
    "bootstrap_issuing",
    "bootstrap_issued",
    "delivery_pending",
    "delivery_acknowledged",
    "delivery_reconciling",
    "connected",
    "reconciliation_required",
)


def _active_predicate() -> sa.TextClause:
    values = ",".join(f"'{value}'" for value in ACTIVE_STATES)
    return sa.text(f"node_id IS NOT NULL AND state IN ({values})")


def _install_postgresql_audit_triggers() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def upgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.alter_column(
            "ticket_hash",
            existing_type=sa.String(length=64),
            nullable=True,
        )
        batch.add_column(
            sa.Column(
                "claim_method",
                sa.String(length=24),
                nullable=False,
                server_default=sa.text("'ticket'"),
            )
        )
        batch.create_check_constraint(
            "ck_device_enrollment_claim_method",
            "claim_method IN ('ticket','managed_node')",
        )
        batch.create_check_constraint(
            "ck_device_enrollment_claim_material",
            "(claim_method = 'ticket' AND ticket_hash IS NOT NULL) OR "
            "(claim_method = 'managed_node' AND ticket_hash IS NULL)",
        )
        batch.create_check_constraint(
            "ck_device_enrollment_managed_node_binding",
            "claim_method <> 'managed_node' OR node_id IS NOT NULL OR "
            "state IN ('rejected','expired')",
        )
    predicate = _active_predicate()
    op.create_index(
        "uq_device_enrollment_active_node",
        "device_enrollment_tickets",
        ["node_id"],
        unique=True,
        postgresql_where=predicate,
        sqlite_where=predicate,
    )
    _install_postgresql_audit_triggers()


def downgrade() -> None:
    bind = op.get_bind()
    managed_rows = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM device_enrollment_tickets "
                "WHERE claim_method = 'managed_node'"
            )
        ).scalar()
        or 0
    )
    if managed_rows:
        raise RuntimeError("refusing to discard managed-node enrollment evidence")
    op.drop_index(
        "uq_device_enrollment_active_node",
        table_name="device_enrollment_tickets",
    )
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.drop_constraint(
            "ck_device_enrollment_managed_node_binding", type_="check"
        )
        batch.drop_constraint("ck_device_enrollment_claim_material", type_="check")
        batch.drop_constraint("ck_device_enrollment_claim_method", type_="check")
        batch.drop_column("claim_method")
        batch.alter_column(
            "ticket_hash",
            existing_type=sa.String(length=64),
            nullable=False,
        )
    _install_postgresql_audit_triggers()
