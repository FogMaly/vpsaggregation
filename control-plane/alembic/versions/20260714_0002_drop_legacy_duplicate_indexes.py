"""Drop duplicate indexes created by prototype schema helpers.

Revision ID: 20260714_0002
Revises: 20260714_0001
Create Date: 2026-07-14
"""
from typing import Sequence, Union

from alembic import op


revision: str = "20260714_0002"
down_revision: Union[str, Sequence[str], None] = "20260714_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


LEGACY_INDEXES = (
    ("idx_provider_inventory_reputation_score", "provider_inventory", ("reputation_score",)),
    ("idx_provider_reputation_provider_id", "provider_reputation", ("provider_id",)),
    ("idx_provider_reputation_score", "provider_reputation", ("reputation_score",)),
    ("idx_transfer_strategies_active", "transfer_strategies", ("is_active",)),
    ("idx_transfer_strategies_strategy_id", "transfer_strategies", ("strategy_id",)),
    ("idx_transfer_strategies_version", "transfer_strategies", ("version",)),
    ("idx_transfer_strategy_audit_action", "transfer_strategy_audit", ("action",)),
    ("idx_transfer_strategy_audit_audit_id", "transfer_strategy_audit", ("audit_id",)),
    ("idx_transfer_strategy_audit_previous", "transfer_strategy_audit", ("previous_strategy_id",)),
    ("idx_transfer_strategy_audit_strategy_id", "transfer_strategy_audit", ("strategy_id",)),
)


def upgrade() -> None:
    for index_name, _, _ in LEGACY_INDEXES:
        op.execute(f'DROP INDEX IF EXISTS "{index_name}"')


def downgrade() -> None:
    for index_name, table_name, columns in LEGACY_INDEXES:
        op.create_index(index_name, table_name, list(columns), unique=False)
