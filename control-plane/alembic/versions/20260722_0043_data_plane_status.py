"""Add authoritative data-plane status and inventory generation latches.

Revision ID: 20260722_0043
Revises: 20260722_0042
Create Date: 2026-07-22
"""
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0043"
down_revision: str | None = "20260722_0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "node_data_plane_status",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("release_sha256", sa.String(length=64), nullable=False),
        sa.Column("process_id", sa.Integer(), nullable=False),
        sa.Column("process_started_at_unix", sa.BigInteger(), nullable=False),
        sa.Column("observed_at", sa.DateTime(), nullable=True),
        sa.Column("server_received_at", sa.DateTime(), nullable=False),
        sa.Column("modes_json", sa.String(length=128), nullable=False, server_default="[]"),
        sa.Column("reported_up", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("provider_status", sa.String(length=16), nullable=False, server_default="disabled"),
        sa.Column("consumer_status", sa.String(length=16), nullable=False, server_default="disabled"),
        sa.Column("promotion_status", sa.String(length=16), nullable=False, server_default="disabled"),
        sa.Column("provider_verified_up", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("consumer_verified_up", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("promotion_verified_up", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provider_verified_at", sa.DateTime(), nullable=True),
        sa.Column("consumer_verified_at", sa.DateTime(), nullable=True),
        sa.Column("promotion_verified_at", sa.DateTime(), nullable=True),
        sa.Column("stale_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("node_id", name="uq_node_data_plane_status_node"),
        sa.CheckConstraint("sequence >= 0", name="ck_node_data_plane_status_sequence"),
        sa.CheckConstraint("process_id > 0", name="ck_node_data_plane_status_process_id"),
        sa.CheckConstraint("process_started_at_unix > 0", name="ck_node_data_plane_status_process_started"),
        sa.CheckConstraint(
            "provider_status IN ('disabled','starting','healthy','degraded','failed')",
            name="ck_node_data_plane_status_provider_state",
        ),
        sa.CheckConstraint(
            "consumer_status IN ('disabled','starting','healthy','degraded','failed')",
            name="ck_node_data_plane_status_consumer_state",
        ),
        sa.CheckConstraint(
            "promotion_status IN ('disabled','starting','healthy','degraded','failed')",
            name="ck_node_data_plane_status_promotion_state",
        ),
    )
    op.create_index(
        "ix_node_data_plane_status_received",
        "node_data_plane_status",
        ["server_received_at"],
    )

    # Existing nodes receive an explicitly stale/disabled row.  This makes a
    # rolling migration fail closed instead of allowing a missing row to pass
    # a compatibility window until the first authenticated heartbeat arrives.
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO node_data_plane_status "
            "(node_id, sequence, release_sha256, process_id, process_started_at_unix, "
            "server_received_at, modes_json, reported_up, provider_status, consumer_status, "
            "promotion_status, provider_verified_up, consumer_verified_up, promotion_verified_up, "
            "created_at, updated_at) "
            "SELECT n.node_id, 0, :release, 1, 1, :stale, '[]', "
            "FALSE, 'disabled', 'disabled', 'disabled', FALSE, FALSE, FALSE, :now, :now "
            "FROM nodes n WHERE NOT EXISTS ("
            "SELECT 1 FROM node_data_plane_status s WHERE s.node_id = n.node_id)"
        ),
        {
            "release": "0" * 64,
            "stale": datetime(1970, 1, 1),
            "now": datetime(1970, 1, 1),
        },
    )

    with op.batch_alter_table("provider_inventory") as batch:
        batch.add_column(sa.Column("unavailable_reason", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("unavailable_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("declared_sequence", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("declared_release_sha256", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("declared_process_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("declared_process_started_at_unix", sa.BigInteger(), nullable=True))
    op.create_index(
        "ix_provider_inventory_unavailable_reason",
        "provider_inventory",
        ["unavailable_reason"],
    )

    # Latch every pre-0043 catalog entry unavailable in the same migration
    # transaction. During a rolling deploy, an older API process does not know
    # about data-plane generations and would otherwise keep selecting it. A
    # current authenticated runtime must redeclare each file after upgrade.
    bind.execute(
        sa.text(
            "UPDATE provider_inventory SET status = 'unavailable', "
            "unavailable_reason = 'data_plane_migration_required', "
            "unavailable_at = :now, updated_at = :now "
            "WHERE status = 'available'"
        ),
        {"now": datetime.utcnow()},
    )
    with op.batch_alter_table("provider_inventory") as batch:
        # Fresh Alembic schemas did not inherit the unique index from the old
        # hand-written SQL migration.  Upsert correctness therefore depended
        # on deployment history and concurrent first declarations could create
        # duplicate rows.  Make the invariant part of the canonical schema.
        batch.create_unique_constraint(
            "uq_provider_inventory_provider_content",
            ["provider_id", "content_hash"],
        )
        batch.create_check_constraint(
            "ck_provider_inventory_available_generation",
            "status <> 'available' OR ("
            "declared_sequence IS NOT NULL AND "
            "declared_release_sha256 IS NOT NULL AND "
            "declared_process_id IS NOT NULL AND "
            "declared_process_started_at_unix IS NOT NULL)",
        )

    if bind.dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "DELETE FROM node_data_plane_status WHERE sequence = 0 "
            "AND release_sha256 = :release AND process_id = 1 "
            "AND process_started_at_unix = 1 AND reported_up = FALSE "
            "AND provider_status = 'disabled' AND consumer_status = 'disabled' "
            "AND promotion_status = 'disabled'"
        ),
        {"release": "0" * 64},
    )
    count = int(bind.execute(sa.text("SELECT count(*) FROM node_data_plane_status")).scalar() or 0)
    if count:
        raise RuntimeError("refusing to discard data-plane status history")
    with op.batch_alter_table("provider_inventory") as batch:
        batch.drop_constraint(
            "ck_provider_inventory_available_generation",
            type_="check",
        )
        batch.drop_constraint(
            "uq_provider_inventory_provider_content",
            type_="unique",
        )
    op.drop_index("ix_provider_inventory_unavailable_reason", table_name="provider_inventory")
    with op.batch_alter_table("provider_inventory") as batch:
        batch.drop_column("declared_process_started_at_unix")
        batch.drop_column("declared_process_id")
        batch.drop_column("declared_release_sha256")
        batch.drop_column("declared_sequence")
        batch.drop_column("unavailable_at")
        batch.drop_column("unavailable_reason")
    op.drop_index("ix_node_data_plane_status_received", table_name="node_data_plane_status")
    op.drop_table("node_data_plane_status")
