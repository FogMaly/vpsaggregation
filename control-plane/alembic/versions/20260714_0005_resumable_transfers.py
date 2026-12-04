"""Add size-aware transfer ranges, leases, and resumable chunks.

Revision ID: 20260714_0005
Revises: 20260714_0004
Create Date: 2026-07-14
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260714_0005"
down_revision: Union[str, Sequence[str], None] = "20260714_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("transfer_requests") as batch_op:
        batch_op.add_column(
            sa.Column("requested_offset", sa.BigInteger(), server_default="0", nullable=False)
        )
        batch_op.add_column(sa.Column("requested_length", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("priority", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("max_parallelism", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("idempotency_key", sa.String(length=128), nullable=True))
        batch_op.create_unique_constraint(
            "uq_transfer_requests_consumer_idempotency",
            ["consumer_id", "idempotency_key"],
        )

    op.add_column(
        "download_plans",
        sa.Column("total_bytes", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column(
        "download_plans",
        sa.Column("requested_offset", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column(
        "download_plans",
        sa.Column("requested_length", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("download_plans", sa.Column("chunk_size", sa.BigInteger(), nullable=True))
    op.add_column(
        "download_plans",
        sa.Column("parallelism", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "download_plans",
        sa.Column("progress_bytes", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("download_plans", sa.Column("claimed_by", sa.String(length=128), nullable=True))
    op.add_column("download_plans", sa.Column("lease_expires_at", sa.DateTime(), nullable=True))
    op.add_column(
        "download_plans",
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "download_plans",
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
    )
    op.add_column("download_plans", sa.Column("started_at", sa.DateTime(), nullable=True))
    op.add_column("download_plans", sa.Column("completed_at", sa.DateTime(), nullable=True))
    op.add_column("download_plans", sa.Column("cancelled_at", sa.DateTime(), nullable=True))
    op.create_index("ix_download_plans_claimed_by", "download_plans", ["claimed_by"], unique=False)
    op.create_index(
        "ix_download_plans_lease_expires_at",
        "download_plans",
        ["lease_expires_at"],
        unique=False,
    )

    op.execute(
        """
        UPDATE download_plans AS plan
        SET total_bytes = manifest.size_bytes,
            requested_length = manifest.size_bytes,
            chunk_size = COALESCE(plan.chunk_size, manifest.chunk_size)
        FROM file_manifests AS manifest
        WHERE manifest.content_hash = plan.content_hash
        """
    )
    op.execute(
        """
        UPDATE download_plans
        SET progress_bytes = requested_length,
            completed_at = COALESCE(completed_at, updated_at)
        WHERE status = 'completed'
        """
    )

    op.create_table(
        "transfer_chunks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("plan_id", sa.String(length=64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("offset", sa.BigInteger(), nullable=False),
        sa.Column("length", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=128), nullable=True),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("alternate_provider_ids_json", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("bytes_completed", sa.BigInteger(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["plan_id"], ["download_plans.plan_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_id", "ordinal", name="uq_transfer_chunks_plan_ordinal"),
    )
    op.create_index("ix_transfer_chunks_chunk_id", "transfer_chunks", ["chunk_id"], unique=True)
    op.create_index("ix_transfer_chunks_plan_id", "transfer_chunks", ["plan_id"], unique=False)
    op.create_index("ix_transfer_chunks_provider_id", "transfer_chunks", ["provider_id"], unique=False)
    op.create_index("ix_transfer_chunks_status", "transfer_chunks", ["status"], unique=False)

    op.execute(
        """
        INSERT INTO transfer_chunks (
            chunk_id, plan_id, ordinal, "offset", length, sha256, provider_id,
            alternate_provider_ids_json, status, bytes_completed, attempt_count,
            max_attempts, error_code, error_message, created_at, updated_at,
            started_at, completed_at
        )
        SELECT
            'chunk_legacy_' || plan.id,
            plan.plan_id,
            0,
            plan.requested_offset,
            plan.requested_length,
            NULL,
            'legacy',
            '[]',
            CASE
                WHEN plan.status = 'completed' THEN 'completed'
                WHEN plan.status = 'failed' THEN 'failed'
                ELSE 'pending'
            END,
            CASE WHEN plan.status = 'completed' THEN plan.requested_length ELSE 0 END,
            0,
            plan.max_attempts,
            NULL,
            NULL,
            plan.created_at,
            plan.updated_at,
            plan.started_at,
            plan.completed_at
        FROM download_plans AS plan
        """
    )

def downgrade() -> None:
    op.drop_index("ix_transfer_chunks_status", table_name="transfer_chunks")
    op.drop_index("ix_transfer_chunks_provider_id", table_name="transfer_chunks")
    op.drop_index("ix_transfer_chunks_plan_id", table_name="transfer_chunks")
    op.drop_index("ix_transfer_chunks_chunk_id", table_name="transfer_chunks")
    op.drop_table("transfer_chunks")

    op.drop_index("ix_download_plans_lease_expires_at", table_name="download_plans")
    op.drop_index("ix_download_plans_claimed_by", table_name="download_plans")
    op.drop_column("download_plans", "cancelled_at")
    op.drop_column("download_plans", "completed_at")
    op.drop_column("download_plans", "started_at")
    op.drop_column("download_plans", "max_attempts")
    op.drop_column("download_plans", "attempt_count")
    op.drop_column("download_plans", "lease_expires_at")
    op.drop_column("download_plans", "claimed_by")
    op.drop_column("download_plans", "progress_bytes")
    op.drop_column("download_plans", "parallelism")
    op.drop_column("download_plans", "chunk_size")
    op.drop_column("download_plans", "requested_length")
    op.drop_column("download_plans", "requested_offset")
    op.drop_column("download_plans", "total_bytes")

    with op.batch_alter_table("transfer_requests") as batch_op:
        batch_op.drop_constraint("uq_transfer_requests_consumer_idempotency", type_="unique")
        batch_op.drop_column("idempotency_key")
        batch_op.drop_column("max_parallelism")
        batch_op.drop_column("priority")
        batch_op.drop_column("requested_length")
        batch_op.drop_column("requested_offset")
