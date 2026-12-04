"""Add opt-in durable control jobs and persistent resource fences.

Revision ID: 20260918_0049
Revises: 20260727_0048
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260918_0049"
down_revision = "20260727_0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "background_jobs",
        sa.Column("job_id", sa.String(64), primary_key=True),
        sa.Column("type", sa.String(64), nullable=False),
        sa.Column("resource_key", sa.String(256), nullable=False),
        sa.Column("idempotency_key", sa.String(256), nullable=False, unique=True),
        sa.Column("payload_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("owner", sa.String(128)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("checkpoint", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('PENDING','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED')", name="ck_background_jobs_status"),
        sa.CheckConstraint("attempt >= 0 AND max_attempts > 0", name="ck_background_jobs_attempts"),
        sa.CheckConstraint("payload_version > 0 AND fencing_token >= 0", name="ck_background_jobs_versions"),
    )
    op.create_index("ix_background_jobs_due", "background_jobs", ["status", "run_after", "priority"])
    op.create_index("ix_background_jobs_resource", "background_jobs", ["resource_key"])
    op.create_table(
        "background_job_resources",
        sa.Column("resource_key", sa.String(256), primary_key=True),
        sa.Column("job_id", sa.String(64)),
        sa.Column("lease_owner", sa.String(128)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.CheckConstraint("fencing_token >= 0", name="ck_background_job_resources_fence"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    count = op.get_bind().scalar(sa.text("SELECT count(*) FROM background_jobs"))
    if count:
        raise RuntimeError("refusing to discard durable job execution evidence")
    op.drop_table("background_job_resources")
    op.drop_table("background_jobs")
