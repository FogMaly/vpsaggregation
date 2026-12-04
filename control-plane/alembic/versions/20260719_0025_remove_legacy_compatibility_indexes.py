"""Remove duplicate ``idx_*`` indexes left by legacy compatibility bootstrap.

Revision ID: 20260719_0025
Revises: 20260719_0024
Create Date: 2026-07-19

The indexes in this revision are historical duplicates of the canonical
``ix_*`` indexes.  They can be present on a production snapshot even after
revision 0002 because the compatibility bootstrap used to recreate them.
The cleanup is intentionally forward-only: a downgrade must not reintroduce
redundant indexes or make schema drift worse.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "20260719_0025"
down_revision: Union[str, Sequence[str], None] = "20260719_0024"
branch_labels = None
depends_on = None


# Keep this list in sync with the names emitted by the pre-Alembic bootstrap
# and revision 0002.  DROP ... IF EXISTS makes upgrades safe on clean schemas.
LEGACY_INDEXES = (
    "idx_provider_inventory_reputation_score",
    "idx_provider_reputation_provider_id",
    "idx_provider_reputation_score",
    "idx_transfer_strategies_active",
    "idx_transfer_strategies_strategy_id",
    "idx_transfer_strategies_version",
    "idx_transfer_strategy_audit_action",
    "idx_transfer_strategy_audit_audit_id",
    "idx_transfer_strategy_audit_previous",
    "idx_transfer_strategy_audit_strategy_id",
)


def upgrade() -> None:
    for index_name in LEGACY_INDEXES:
        op.drop_index(index_name, if_exists=True)


def downgrade() -> None:
    # These were redundant compatibility artifacts.  Recreating them during a
    # rollback would immediately reintroduce the drift this revision removes.
    pass
