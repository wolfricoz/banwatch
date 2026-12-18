"""Add the ban_reports table

Stores each /appeal report (who reported which ban, when, why) and how BanWatch staff handled it. Until now a report
was only a post in the staff channel, which is purged after 90 days. A report row is deleted together with its ban
record (ON DELETE CASCADE, and Bans.reports in the ORM), so it never outlives the ban.

A new table with its own new id sequence: nothing is inserted into an existing table, so the lagging sequences of
the converted tables do not affect it. Reports made before this revision were never stored and are not backfilled.

Revision ID: b4e7d2a9c6f1
Revises: a8d3f6c1e5b2
Create Date: 2026-12-18 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b4e7d2a9c6f1'
down_revision: Union[str, None] = 'a8d3f6c1e5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ban_reports',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('ban_id', sa.BigInteger(), sa.ForeignKey('bans.ban_id', ondelete='CASCADE'), nullable=False),
        sa.Column('reporter_id', sa.BigInteger(), nullable=False),
        sa.Column('guild_id', sa.BigInteger(), nullable=False),
        sa.Column('reason', sa.String(length=4096), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('message_id', sa.BigInteger(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='open'),
        sa.Column('outcome', sa.String(length=32), nullable=True),
        sa.Column('handled_by', sa.BigInteger(), nullable=True),
        sa.Column('handled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_ban_reports_ban_id', 'ban_reports', ['ban_id'])
    op.create_index('ix_ban_reports_reporter_id', 'ban_reports', ['reporter_id'])


# ============================================================
def downgrade() -> None:
    op.drop_index('ix_ban_reports_reporter_id', table_name='ban_reports')
    op.drop_index('ix_ban_reports_ban_id', table_name='ban_reports')
    op.drop_table('ban_reports')
