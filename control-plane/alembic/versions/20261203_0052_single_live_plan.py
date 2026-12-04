"""At most one active/running/paused download plan per transfer request.

The upgrade refuses to run while existing data already violates the rule, so
an operator resolves duplicates explicitly instead of losing a plan silently.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0052"
down_revision = "20261202_0051"
branch_labels = None
depends_on = None

LIVE_PLAN_PREDICATE = "status IN ('active', 'running', 'paused')"


def upgrade():
    bind = op.get_bind()
    duplicates = bind.scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT request_id FROM download_plans "
            f"WHERE {LIVE_PLAN_PREDICATE} GROUP BY request_id HAVING count(*) > 1) d"
        )
    )
    if duplicates:
        raise RuntimeError(
            f"{duplicates} transfer request(s) have more than one live plan; resolve them before upgrading"
        )
    op.create_index(
        "uq_download_plans_live_request",
        "download_plans",
        ["request_id"],
        unique=True,
        postgresql_where=sa.text(LIVE_PLAN_PREDICATE),
        sqlite_where=sa.text(LIVE_PLAN_PREDICATE),
    )


def downgrade():
    op.drop_index("uq_download_plans_live_request", table_name="download_plans")
