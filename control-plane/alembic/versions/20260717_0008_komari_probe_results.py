"""Add Komari-compatible probe results to node metric history.

Revision ID: 20260717_0008
Revises: 20260717_0007
Create Date: 2026-07-17
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260717_0008"
down_revision: Union[str, Sequence[str], None] = "20260717_0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("node_metric_samples", sa.Column("probe_results_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("node_metric_samples", "probe_results_json")
