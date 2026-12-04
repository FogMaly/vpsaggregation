"""Record the latest node installation result.

Revision ID: 20260719_0010
Revises: 20260718_0009
Create Date: 2026-07-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260719_0010"
down_revision: Union[str, Sequence[str], None] = "20260718_0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("nodes", sa.Column("last_install_status", sa.String(length=16), nullable=True))
    op.add_column("nodes", sa.Column("last_install_scheduler", sa.String(length=32), nullable=True))
    op.add_column("nodes", sa.Column("last_install_message", sa.Text(), nullable=True))
    op.add_column("nodes", sa.Column("last_install_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("nodes", "last_install_at")
    op.drop_column("nodes", "last_install_message")
    op.drop_column("nodes", "last_install_scheduler")
    op.drop_column("nodes", "last_install_status")
