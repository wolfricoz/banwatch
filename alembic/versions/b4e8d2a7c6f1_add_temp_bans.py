"""Add temp_bans: when a temporary ban (/ban with days) has to be lifted

A row goes when the ban is lifted, by the bot or by a moderator, and with its server.

Revision ID: b4e8d2a7c6f1
Revises: a9d3e6b1c8f4
Create Date: 2026-12-30 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b4e8d2a7c6f1'
down_revision: Union[str, None] = 'a9d3e6b1c8f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'temp_bans',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('guild_id', sa.BigInteger(), sa.ForeignKey('servers.id', ondelete='CASCADE'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('user_id', 'guild_id', name='uq_temp_bans_user_guild'),
    )
    op.create_index('ix_temp_bans_expires_at', 'temp_bans', ['expires_at'])


# ============================================================
def downgrade() -> None:
    op.drop_index('ix_temp_bans_expires_at', table_name='temp_bans')
    op.drop_table('temp_bans')
