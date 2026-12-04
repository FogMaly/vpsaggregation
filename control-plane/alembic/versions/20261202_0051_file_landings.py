"""入库确认: durable verified full-file landings and an optional library folder per request."""

import sqlalchemy as sa
from alembic import op

revision = "20261202_0051"
down_revision = "20261016_0050"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("transfer_requests", sa.Column("target_folder", sa.String(255), nullable=True))
    op.create_table(
        "file_landings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("landing_id", sa.String(64), nullable=False),
        sa.Column("plan_id", sa.String(64), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(128), nullable=False),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("storage_node", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("verification", sa.String(16), nullable=False),
        sa.Column("stored_path", sa.String(1024)),
        sa.Column("library_path", sa.String(1024)),
        sa.Column("target_folder", sa.String(255)),
        sa.Column("landed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "verification IN ('full_hash','chunk_hashes')", name="ck_file_landing_verification"
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_file_landing_size"),
    )
    op.create_index("ix_file_landings_landing_id", "file_landings", ["landing_id"], unique=True)
    op.create_index("ix_file_landings_plan_id", "file_landings", ["plan_id"], unique=True)
    op.create_index("ix_file_landings_request_id", "file_landings", ["request_id"])
    op.create_index("ix_file_landings_content_hash", "file_landings", ["content_hash"])
    op.create_index("ix_file_landings_node_id", "file_landings", ["node_id"])
    op.create_index("ix_file_landings_landed_at", "file_landings", ["landed_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM file_landings")):
        raise RuntimeError("refusing to discard landing evidence")
    op.drop_table("file_landings")
    op.drop_column("transfer_requests", "target_folder")
