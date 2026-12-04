"""Add per-node control and update policy.

Revision ID: 20260718_0009
Revises: 20260717_0008
Create Date: 2026-07-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260718_0009"
down_revision: Union[str, Sequence[str], None] = "20260717_0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("nodes", sa.Column("remote_exec_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("nodes", sa.Column("auto_update_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("nodes", sa.Column("desired_agent_version", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("nodes", "desired_agent_version")
    op.drop_column("nodes", "auto_update_enabled")
    op.drop_column("nodes", "remote_exec_enabled")
