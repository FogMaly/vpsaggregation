"""Durable, bounded source -> dynamically selected VPS -> NAS distribution."""

import sqlalchemy as sa
from alembic import op

revision = "20261016_0050"
down_revision = "20260918_0049"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "distribution_tasks",
        sa.Column("task_id", sa.String(64), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(256), nullable=False),
        sa.Column("content_hash", sa.String(71), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("source_node_id", sa.String(64), nullable=False),
        sa.Column("consumer_id", sa.String(64), nullable=False),
        sa.Column("primary_node_id", sa.String(64), nullable=False),
        sa.Column("seed_request_id", sa.String(64), nullable=False, unique=True),
        sa.Column("delivery_request_id", sa.String(64), nullable=False, unique=True),
        sa.Column("selection_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('seeding','publishing','delivering','completed','failed')",
            name="ck_distribution_status",
        ),
        sa.CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 33554432", name="ck_distribution_size"
        ),
    )
    op.create_index(
        "ix_distribution_tasks_primary_node_id",
        "distribution_tasks",
        ["primary_node_id"],
    )
    op.create_index("ix_distribution_tasks_status", "distribution_tasks", ["status"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM distribution_tasks")):
        raise RuntimeError("refusing to discard distribution evidence")
    op.drop_table("distribution_tasks")
