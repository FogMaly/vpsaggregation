"""Add claim-bound, replayable bootstrap credential delivery.

Revision ID: 20260721_0034
Revises: 20260721_0033
Create Date: 2026-07-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260721_0034"
down_revision: str | None = "20260721_0033"
branch_labels = None
depends_on = None


OLD_STATES = (
    "issued",
    "claimed",
    "approved",
    "bootstrap_issuing",
    "bootstrap_issued",
    "connected",
    "rejected",
    "expired",
    "reconciliation_required",
)
STATES = OLD_STATES + (
    "delivery_pending",
    "delivery_acknowledged",
    "delivery_reconciling",
)


def _values(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)


def upgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.drop_constraint("ck_device_enrollment_state", type_="check")
        batch.add_column(sa.Column("bootstrap_auth_key_envelope", sa.Text(), nullable=True))
        batch.add_column(
            sa.Column("bootstrap_binding_token_envelope", sa.Text(), nullable=True)
        )
        batch.add_column(sa.Column("bootstrap_delivery_version", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("bootstrap_login_server", sa.String(length=512), nullable=True))
        batch.add_column(sa.Column("bootstrap_expiration_at", sa.DateTime(), nullable=True))
        batch.add_column(
            sa.Column("bootstrap_delivery_acknowledged_at", sa.DateTime(), nullable=True)
        )
        batch.add_column(
            sa.Column("bootstrap_delivery_lease_token", sa.String(length=64), nullable=True)
        )
        batch.add_column(
            sa.Column("bootstrap_delivery_lease_expires_at", sa.DateTime(), nullable=True)
        )
        batch.create_check_constraint(
            "ck_device_enrollment_state",
            f"state IN ({_values(STATES)})",
        )
        batch.create_check_constraint(
            "ck_device_enrollment_delivery_version",
            "bootstrap_delivery_version IS NULL OR bootstrap_delivery_version = 1",
        )
        batch.create_index(
            "ix_device_enrollment_delivery_expiry",
            ["state", "bootstrap_expiration_at"],
            unique=False,
        )

    # A timed-out delivery can be safely revoked and retried under the same
    # claim. Each Provider attempt keeps its own immutable outbox identity.
    op.drop_index(
        "ix_device_enrollment_bootstrap_mutations_enrollment_id",
        table_name="device_enrollment_bootstrap_mutations",
    )
    op.create_index(
        "ix_device_enrollment_bootstrap_mutations_enrollment_id",
        "device_enrollment_bootstrap_mutations",
        ["enrollment_id"],
        unique=False,
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    active = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM device_enrollment_tickets "
                "WHERE state IN ('delivery_pending','delivery_acknowledged','delivery_reconciling') "
                "OR bootstrap_auth_key_envelope IS NOT NULL "
                "OR bootstrap_binding_token_envelope IS NOT NULL"
            )
        ).scalar()
        or 0
    )
    duplicate_attempts = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM ("
                "SELECT enrollment_id FROM device_enrollment_bootstrap_mutations "
                "GROUP BY enrollment_id HAVING count(*) > 1"
                ") AS repeated_enrollments"
            )
        ).scalar()
        or 0
    )
    if active or duplicate_attempts:
        raise RuntimeError("refusing to discard replayable bootstrap delivery history")

    op.drop_index(
        "ix_device_enrollment_bootstrap_mutations_enrollment_id",
        table_name="device_enrollment_bootstrap_mutations",
    )
    op.create_index(
        "ix_device_enrollment_bootstrap_mutations_enrollment_id",
        "device_enrollment_bootstrap_mutations",
        ["enrollment_id"],
        unique=True,
    )
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.drop_index("ix_device_enrollment_delivery_expiry")
        batch.drop_constraint("ck_device_enrollment_delivery_version", type_="check")
        batch.drop_constraint("ck_device_enrollment_state", type_="check")
        batch.create_check_constraint(
            "ck_device_enrollment_state",
            f"state IN ({_values(OLD_STATES)})",
        )
        batch.drop_column("bootstrap_delivery_lease_expires_at")
        batch.drop_column("bootstrap_delivery_lease_token")
        batch.drop_column("bootstrap_delivery_acknowledged_at")
        batch.drop_column("bootstrap_expiration_at")
        batch.drop_column("bootstrap_login_server")
        batch.drop_column("bootstrap_delivery_version")
        batch.drop_column("bootstrap_binding_token_envelope")
        batch.drop_column("bootstrap_auth_key_envelope")
